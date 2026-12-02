"""Audio-DLSS lossy-to-24-bit WAV & AIFF music restoration engine for ForMyDJs.

SPDX-License-Identifier: MIT AND Apache-2.0 AND CC-BY-SA-4.0
ForMyDJ pipeline, RIFF/AIFF writers, codec-domain conditioning bridge, and anti-bleed
DSP fusion are licensed under MIT. Embedded neural architecture definitions carry
upstream attribution: ApolloNet adapted from Kai Li & Yi Luo (arXiv:2409.08514,
CC BY-SA 4.0) / ZFTurbo MSST (MIT); MPASCNet adapted from Xinghour (Apache-2.0).
See THIRD_PARTY_NOTICES.md for full license details and weight SHA-256 digests.

Stages:
  1. Unclipped 32-bit float stereo decode at 44.1 kHz (native float Opus + 28-bit SoXR
     resampling for 48 kHz YouTube streams) + truncation guard.
  2. Multi-window active-frame spectral cutoff & low-Nyquist forensics (Class A/B/C).
  3. Reverb-safe HPSS + slope-guarded drum pre-echo scrub (Class A) & sub-90 Hz phase guard.
  4. Deterministic 44.1 kHz music restoration via Apollo (MPS/CUDA) with Codec-Domain
     Conditioning Bridge for Fake-320 / AAC / Opus transcodes (MPASCNet fallback on CPU).
  5. Anti-Bleed Co-Envelope Fusion & Fullband Opus CELT Repair: 1025-tap complementary Kaiser
     passband lock (zero alteration of original instruments below cutoff), asymmetric
     inter-hit anti-bleed gate (zero bleed onto vocals/pads/silence), quadrature >15.2 kHz
     stereo width repair for YouTube Opus, [8 kHz..cutoff] stereo pan lock, and Pearson >= 0.35
     club mono-compatibility coherence clamp.
  6. Full-track 4x oversampled -0.3 dBTP lookahead de-overshoot ceiling, 24-bit TPDF dither,
     and canonical 0x0001 WAVE_FORMAT_PCM WAV or FORM/AIFF (pcm_s24be + ID3v2 + cover art)
     export with bit-identical 24-bit audio samples.
"""

from collections import defaultdict
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from typing import Any
import urllib.request
from pathlib import Path

from app.config import CACHE_DIR, RESTORE_VENV_DIR
from app.tooling import FFMPEG, FFPROBE


MODEL_DIR = CACHE_DIR / "models"
LEGACY_UNUSED_MODEL_FILES = ("universr_audio.bin", "universr_config.yaml")
_VENV_BOOTSTRAP_LOCK = threading.Lock()

APOLLO_WEIGHTS = MODEL_DIR / "apollo_music.bin"
APOLLO_URL = "https://huggingface.co/JusperLee/Apollo/resolve/c68bd80fdd9c0d93d2f4a833cb154624f660a561/pytorch_model.bin"
APOLLO_SHA256 = "99d9af7f1ff20e63c393035513a655392818d66b4d7fc23d658175c1f15e8d76"
APOLLO_MAX_BYTES = 80_000_000

MPASCNET_WEIGHTS = MODEL_DIR / "mpascnet_best.pt"
MPASCNET_URL = "https://huggingface.co/Xinghour/MPASCNet/resolve/2703c2709dcb90bc24c35bfa272b6e6f6a7f3177/best"
MPASCNET_SHA256 = "641ba891ca4cfb4589e932b174b73569d2d78ead3d5e750f3f9d5eb6d416bc19"
MPASCNET_MAX_BYTES = 35_000_000

TARGET_SR = 44100
TARGET_DBTP = -0.3
JSON_SENTINEL = "FORMYDJ_RESTORE_JSON:"

LOSSLESS_SOURCE_CODECS = frozenset({
    "flac", "alac", "wav", "aiff", "ape", "tta", "wv",
    "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be", "pcm_s32le", "pcm_s32be", "pcm_f32le", "pcm_f32be",
})


def _sanitize_name(value, fallback="Unknown"):
    value = re.sub(r'[\/\\?%*|"<>:]', "", value or "")
    value = re.sub(r"\s+", " ", value).strip()
    return value or fallback


def _unique_pcm_path(folder: Path, stem: str, suffix: str = "wav") -> Path:
    ext = suffix.lstrip(".").lower()
    candidate = folder / f"{stem}.{ext}"
    index = 2
    while candidate.exists():
        candidate = folder / f"{stem} {index}.{ext}"
        index += 1
    return candidate


def _unique_wav_path(folder: Path, stem: str) -> Path:
    return _unique_pcm_path(folder, stem, "wav")


def _pack_subchunk(tag: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if (len(payload) % 2 == 1) else b""
    return tag + struct.pack("<I", len(payload)) + payload + pad


def _pack_iff_chunk(tag: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if (len(payload) % 2 == 1) else b""
    return tag + struct.pack(">I", len(payload)) + payload + pad


def _ieee754_extended_80(rate: int) -> bytes:
    """Encode a positive integer sample rate as big-endian 80-bit IEEE 754 extended float for AIFF COMM."""
    if rate == 44100:
        return b"\x40\x0e\xac\x44\x00\x00\x00\x00\x00\x00"
    if rate <= 0:
        return b"\x00" * 10
    exp = int(math.floor(math.log2(float(rate))))
    mantissa = int(round((float(rate) / (2.0 ** exp)) * (1 << 63)))
    if mantissa >= (1 << 64):
        mantissa >>= 1
        exp += 1
    return struct.pack(">HQ", 16383 + exp, mantissa)


def write_form_pcm24_aiff(
    output_path: Path,
    pcm24_be_bytes: bytes,
    sample_rate: int,
    title: str,
    artist: str,
    genre: str = None,
    thumbnail_path: Path = None,
) -> None:
    """Write a canonical uncompressed FORM/AIFF 24-bit big-endian stereo file with ID3v2 + cover art."""
    channels = 2
    bits_per_sample = 24
    bytes_per_frame = channels * (bits_per_sample // 8)
    num_frames = len(pcm24_be_bytes) // bytes_per_frame

    comm_payload = struct.pack(">hIh", channels, num_frames, bits_per_sample) + _ieee754_extended_80(sample_rate)
    comm_chunk = _pack_iff_chunk(b"COMM", comm_payload)
    name_chunk = _pack_iff_chunk(b"NAME", (title or "Unknown Title").encode("utf-8", errors="ignore"))
    auth_chunk = _pack_iff_chunk(b"AUTH", (artist or "Unknown Artist").encode("utf-8", errors="ignore"))
    ssnd_payload = struct.pack(">II", 0, 0) + pcm24_be_bytes
    ssnd_chunk = _pack_iff_chunk(b"SSND", ssnd_payload)

    form_body = b"AIFF" + comm_chunk + name_chunk + auth_chunk + ssnd_chunk
    raw_bytes = b"FORM" + struct.pack(">I", len(form_body)) + form_body

    # Write pure-Python FORM/AIFF first, then losslessly mux ID3v2 tags + optional cover art via ffmpeg -c:a copy
    raw_tmp = output_path.with_suffix(".raw.aiff")
    raw_tmp.write_bytes(raw_bytes)
    try:
        has_cover = thumbnail_path is not None and Path(thumbnail_path).exists()
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(raw_tmp)]
        if has_cover:
            cmd += ["-i", str(thumbnail_path), "-map", "0:a", "-map", "1:v", "-c:a", "copy", "-c:v", "mjpeg"]
        else:
            cmd += ["-vn", "-c:a", "copy"]
        cmd += [
            "-write_id3v2", "1",
            "-metadata", f"title={title}",
            "-metadata", f"artist={artist}",
            "-metadata", "comment=ForMyDJs 24-bit Studio Restoration",
        ]
        if genre:
            cmd += ["-metadata", f"genre={genre}"]
        cmd += ["-f", "aiff", str(output_path)]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if res.returncode != 0 or not output_path.exists():
            err_msg = res.stderr.decode("utf-8", errors="ignore").strip() or "ffmpeg AIFF metadata/artwork mux failed"
            raise RuntimeError(err_msg)
    finally:
        raw_tmp.unlink(missing_ok=True)

    with output_path.open("rb") as check_f:
        head = check_f.read(12)
    if head[:4] != b"FORM" or head[8:12] != b"AIFF":
        raise RuntimeError(f"AIFF header verification failed: expected FORM....AIFF, got {head!r}")


def write_riff_pcm24_wav(output_path: Path, pcm24_le_bytes: bytes, sample_rate: int, title: str, artist: str) -> None:
    """Write a canonical 0x0001 WAVE_FORMAT_PCM 24-bit stereo WAV (prevents CDJ E-8305)."""
    channels = 2
    bits_per_sample = 24
    block_align = channels * (bits_per_sample // 8)
    byte_rate = sample_rate * block_align

    fmt_payload = struct.pack(
        "<HHIIHH",
        0x0001,  # wFormatTag = WAVE_FORMAT_PCM (never 0xFFFE Extensible)
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
    )
    fmt_chunk = _pack_subchunk(b"fmt ", fmt_payload)

    def _info_item(code: bytes, text: str) -> bytes:
        raw = (text or "").encode("utf-8", errors="ignore") + b"\x00"
        return _pack_subchunk(code, raw)

    info_body = (
        b"INFO"
        + _info_item(b"INAM", title)
        + _info_item(b"IART", artist)
        + _info_item(b"ISFT", "ForMyDJs 24-bit Studio Restoration")
    )
    list_chunk = _pack_subchunk(b"LIST", info_body)
    data_chunk = _pack_subchunk(b"data", pcm24_le_bytes)

    riff_body = b"WAVE" + fmt_chunk + list_chunk + data_chunk
    header = b"RIFF" + struct.pack("<I", len(riff_body))
    with output_path.open("wb") as handle:
        handle.write(header)
        handle.write(riff_body)

    with output_path.open("rb") as check_f:
        head = check_f.read(24)
    tag = struct.unpack("<H", head[20:22])[0]
    if tag != 0x0001:
        raise RuntimeError(f"WAV header verification failed: expected 0x0001, got 0x{tag:04X}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _ensure_verified_weights(target_path: Path, url: str, expected_sha256: str, max_bytes: int) -> Path:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        if _sha256_file(target_path) == expected_sha256:
            return target_path
        target_path.unlink(missing_ok=True)

    tmp_path = target_path.with_suffix(".part")
    digest = hashlib.sha256()
    total = 0
    req = urllib.request.Request(url, headers={"User-Agent": "ForMyDJs/0.3"})
    with urllib.request.urlopen(req, timeout=180) as resp, tmp_path.open("wb") as out:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                tmp_path.unlink(missing_ok=True)
                raise RuntimeError(f"Weight download exceeded safety cap ({max_bytes} bytes)")
            digest.update(chunk)
            out.write(chunk)

    actual = digest.hexdigest()
    if actual != expected_sha256:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"Checkpoint SHA-256 mismatch: expected {expected_sha256}, got {actual}")
    tmp_path.replace(target_path)
    return target_path


def ensure_apollo_weights() -> Path:
    return _ensure_verified_weights(APOLLO_WEIGHTS, APOLLO_URL, APOLLO_SHA256, APOLLO_MAX_BYTES)


def ensure_mpascnet_weights() -> Path:
    return _ensure_verified_weights(MPASCNET_WEIGHTS, MPASCNET_URL, MPASCNET_SHA256, MPASCNET_MAX_BYTES)


def cleanup_unused_models() -> list:
    """Remove legacy discarded prototype checkpoints (e.g., 218 MB UniverSR) to keep disk small."""
    removed = []
    for name in LEGACY_UNUSED_MODEL_FILES:
        path = MODEL_DIR / name
        if path.exists():
            try:
                path.unlink()
                removed.append(str(path))
            except OSError:
                pass
    return removed


def _managed_venv_python(venv_dir: Path = RESTORE_VENV_DIR) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python3"


def _has_local_dsp_and_torch() -> tuple:
    has_scipy = False
    has_torch = False
    try:
        import numpy  # noqa: F401
        import scipy  # noqa: F401
        has_scipy = True
    except ImportError:
        pass
    try:
        import torch  # noqa: F401
        has_torch = True
    except ImportError:
        pass
    return has_scipy, has_torch


def _python_candidates() -> list:
    candidates = []
    env_py = os.environ.get("FORMYDJ_PYTHON")
    if env_py:
        candidates.append(env_py)
    candidates.append(str(_managed_venv_python()))
    if os.name == "nt":
        for name in ("python", "python3"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    else:
        candidates.extend([
            "/opt/homebrew/bin/python3.12",
            "/opt/homebrew/bin/python3.11",
            "/opt/homebrew/bin/python3.10",
            "/opt/homebrew/bin/python3.9",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3.12",
            "/usr/local/bin/python3.11",
            "/usr/local/bin/python3.10",
            "/usr/local/bin/python3.9",
            "/usr/local/bin/python3",
            "/usr/bin/python3",
        ])
        for name in ("python3.12", "python3.11", "python3.10", "python3.9", "python3"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    deduped = []
    seen = set()
    for cand in candidates:
        if cand and cand not in seen:
            seen.add(cand)
            deduped.append(cand)
    return deduped


def _discover_restore_python() -> str:
    cur = str(Path(sys.executable).resolve())
    for cand in _python_candidates():
        p = Path(cand)
        if not p.exists() or not os.access(str(p), os.X_OK):
            continue
        try:
            if str(p.resolve()) == cur:
                continue
        except Exception:
            pass
        probe = subprocess.run(
            [str(p), "-c", "import numpy, scipy, torch"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if probe.returncode == 0:
            return str(p)
    return ""


def _pick_bootstrap_base_python() -> str:
    """Find a local Python 3.9-3.12 interpreter capable of creating an Audio-DLSS venv."""
    all_cands = [sys.executable] + _python_candidates()
    for cand in all_cands:
        p = Path(cand)
        if not p.exists() or not os.access(str(p), os.X_OK):
            continue
        probe = subprocess.run(
            [str(p), "-c", "import sys, venv; sys.exit(0 if (3, 9) <= sys.version_info[:2] < (3, 13) else 1)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if probe.returncode == 0:
            return str(p)
    return ""


def bootstrap_restore_venv(force: bool = False) -> str:
    """Create a small isolated Audio-DLSS venv under CACHE_DIR if no local Python has torch/scipy."""
    if not force:
        if os.environ.get("FORMYDJ_AUTO_INSTALL_RESTORE", "1") == "0":
            return ""
        if "PYTEST_CURRENT_TEST" in os.environ:
            return ""
    with _VENV_BOOTSTRAP_LOCK:
        existing = _discover_restore_python()
        if existing:
            return existing
        base_py = _pick_bootstrap_base_python()
        if not base_py:
            return ""
        venv_py = _managed_venv_python()
        if not venv_py.exists():
            RESTORE_VENV_DIR.parent.mkdir(parents=True, exist_ok=True)
            mk = subprocess.run(
                [base_py, "-m", "venv", str(RESTORE_VENV_DIR)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if mk.returncode != 0 or not venv_py.exists():
                return ""
        pip_cmd = [str(venv_py), "-m", "pip", "install", "--no-cache-dir", "--quiet"]
        # On Linux, pull PyTorch's lean CPU wheels by default to avoid downloading multi-GB CUDA toolkits.
        if sys.platform.startswith("linux"):
            pip_cmd += ["--extra-index-url", "https://download.pytorch.org/whl/cpu"]
        pip_cmd += ["numpy>=1.26", "scipy>=1.11", "torch>=2.2"]
        inst = subprocess.run(pip_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if inst.returncode != 0:
            return ""
        verify = subprocess.run(
            [str(venv_py), "-c", "import numpy, scipy, torch"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return str(venv_py) if verify.returncode == 0 else ""


def restore_to_pcm24(
    source_path,
    metadata,
    output_dir,
    workdir,
    output_format="wav",
    thumbnail_path=None,
    allow_neural=True,
    engine="auto",
    ceiling_dbtp: float = TARGET_DBTP,
):
    """Run the 6-stage Audio-DLSS pipeline into 24-bit WAV or 24-bit AIFF and return (output_path, stats_dict)."""
    fmt = (output_format or "wav").lower()
    if fmt not in {"wav", "aiff"}:
        raise ValueError(f"Unsupported 24-bit PCM container: {output_format}")

    artist = _sanitize_name(metadata.get("artist") or metadata.get("uploader") or "Unknown Artist", "Unknown Artist")
    title = _sanitize_name(metadata.get("title") or Path(source_path).stem, "Unknown Title")
    genre = _sanitize_name(metadata.get("genre"), "") if metadata.get("genre") else None
    output_folder = Path(output_dir).expanduser()
    output_folder.mkdir(parents=True, exist_ok=True)
    output_path = _unique_pcm_path(output_folder, _sanitize_name(f"{title} - {artist}"), fmt)

    source_sr = metadata.get("sample_rate")
    source_bitrate = metadata.get("source_bitrate")
    source_codec = metadata.get("source_codec")
    expected_duration = metadata.get("duration")
    thumb_str = str(thumbnail_path) if (thumbnail_path and Path(thumbnail_path).exists()) else None
    if fmt == "aiff" and thumb_str is None and workdir is not None:
        extracted_cover = Path(workdir) / "extracted_cover.jpg"
        ext_res = subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-i", str(source_path), "-an", "-c:v", "mjpeg", "-frames:v", "1", str(extracted_cover),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if ext_res.returncode == 0 and extracted_cover.exists() and extracted_cover.stat().st_size > 0:
            thumb_str = str(extracted_cover)

    has_scipy, has_torch = _has_local_dsp_and_torch()
    if not has_scipy or (allow_neural and not has_torch):
        alt_py = _discover_restore_python() or bootstrap_restore_venv()
        if alt_py:
            payload = {
                "source_path": str(source_path),
                "output_path": str(output_path),
                "output_format": fmt,
                "title": title,
                "artist": artist,
                "genre": genre,
                "thumbnail_path": thumb_str,
                "allow_neural": bool(allow_neural),
                "engine": str(engine or "auto"),
                "source_sr": int(source_sr) if source_sr else None,
                "source_bitrate": int(source_bitrate) if source_bitrate else None,
                "source_codec": str(source_codec) if source_codec else None,
                "expected_duration": float(expected_duration) if expected_duration else None,
                "ceiling_dbtp": float(ceiling_dbtp),
            }
            repo_root = str(Path(__file__).resolve().parents[1])
            cmd = [
                alt_py,
                "-c",
                "import json, sys; sys.path.insert(0, sys.argv[1]); "
                "from app.restoration import JSON_SENTINEL, _execute_pipeline_in_process; "
                "print(JSON_SENTINEL + json.dumps(_execute_pipeline_in_process(**json.loads(sys.argv[2]))))",
                repo_root,
                json.dumps(payload),
            ]
            res = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if res.returncode == 0:
                for line in reversed(res.stdout.splitlines()):
                    if line.startswith(JSON_SENTINEL):
                        try:
                            stats = json.loads(line[len(JSON_SENTINEL) :])
                            return output_path, stats
                        except json.JSONDecodeError:
                            break

    stats = _execute_pipeline_in_process(
        source_path=str(source_path),
        output_path=str(output_path),
        output_format=fmt,
        title=title,
        artist=artist,
        genre=genre,
        thumbnail_path=thumb_str,
        allow_neural=bool(allow_neural),
        engine=str(engine or "auto"),
        source_sr=int(source_sr) if source_sr else None,
        source_bitrate=int(source_bitrate) if source_bitrate else None,
        source_codec=str(source_codec) if source_codec else None,
        expected_duration=float(expected_duration) if expected_duration else None,
        ceiling_dbtp=float(ceiling_dbtp),
    )
    return output_path, stats


def restore_to_wav24(source_path, metadata, output_dir, workdir, allow_neural=True, engine="auto", ceiling_dbtp: float = TARGET_DBTP):
    """Backwards-compatible wrapper exporting 24-bit 0x0001 WAV."""
    return restore_to_pcm24(
        source_path=source_path,
        metadata=metadata,
        output_dir=output_dir,
        workdir=workdir,
        output_format="wav",
        thumbnail_path=None,
        allow_neural=allow_neural,
        engine=engine,
        ceiling_dbtp=ceiling_dbtp,
    )


def _execute_pipeline_in_process(
    source_path: str,
    output_path: str,
    title: str,
    artist: str,
    output_format: str = "wav",
    genre: str = None,
    thumbnail_path: str = None,
    allow_neural: bool = True,
    engine: str = "auto",
    source_sr: int = None,
    source_bitrate: int = None,
    source_codec: str = None,
    expected_duration: float = None,
    ceiling_dbtp: float = TARGET_DBTP,
) -> dict:
    fmt = (output_format or "wav").lower()
    is_aiff = fmt == "aiff"
    container_tag = "FORM/AIFF" if is_aiff else "0x0001"
    pcm_codec = "pcm_s24be" if is_aiff else "pcm_s24le"

    # Stage 1: Unclipped 32-bit float stereo decode at 44.1 kHz (28-bit linear-phase SoXR when available)
    soxr_af = f"aresample={TARGET_SR}:resampler=soxr:precision=28"
    decode_cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-i", source_path,
        "-vn", "-ac", "2", "-af", soxr_af, "-f", "f32le", "pipe:1",
    ]
    proc = subprocess.run(decode_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0 or len(proc.stdout) < 8:
        proc = subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-i", source_path,
                "-vn", "-ac", "2", "-ar", str(TARGET_SR), "-f", "f32le", "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    if (proc.returncode != 0 or len(proc.stdout) < 8) and str(source_path).lower().endswith(".mp3"):
        # FFmpeg 8 format probe can mis-sniff single-frame (<40 ms) MP3 files without explicit demuxer hint
        proc = subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-f", "mp3", "-i", source_path,
                "-vn", "-ac", "2", "-ar", str(TARGET_SR), "-f", "f32le", "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    if proc.returncode != 0 or len(proc.stdout) < 8:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="ignore").strip() or "Failed to decode audio")

    total_floats = len(proc.stdout) // 4
    n_frames_check = total_floats // 2
    if expected_duration and expected_duration > 2.0:
        decoded_sec = n_frames_check / float(TARGET_SR)
        if decoded_sec < expected_duration * 0.5:
            raise RuntimeError(
                f"Source audio appears truncated during decode ({decoded_sec:.2f}s vs {expected_duration:.2f}s expected)"
            )

    try:
        import numpy as np
        from scipy import ndimage, signal
    except ImportError:
        count = (len(proc.stdout) // 8) * 2
        floats = struct.unpack(f"<{count}f", proc.stdout[: count * 4])
        peak = max((abs(v) for v in floats), default=0.0)
        ceiling = 10.0 ** (TARGET_DBTP / 20.0)
        gain = min(1.0, ceiling / peak) if peak > 1e-9 else 1.0
        scale24 = 8388607.0
        byte_order = "big" if is_aiff else "little"
        buf = bytearray(count * 3)
        for idx, val in enumerate(floats):
            s = max(-8388608, min(8388607, int(round(val * gain * scale24))))
            buf[idx * 3 : idx * 3 + 3] = int(s).to_bytes(3, byte_order, signed=True)
        if is_aiff:
            write_form_pcm24_aiff(
                Path(output_path),
                bytes(buf),
                TARGET_SR,
                title,
                artist,
                genre=genre,
                thumbnail_path=Path(thumbnail_path) if thumbnail_path else None,
            )
        else:
            write_riff_pcm24_wav(Path(output_path), bytes(buf), TARGET_SR, title, artist)
        return {
            "mode": "stdlib_24bit_headroom",
            "route_class": "stdlib_no_dsp",
            "output_format": fmt,
            "pcm_codec": pcm_codec,
            "peak_meter": "sample_peak_fallback",
            "cutoff_hz": None,
            "restored_top_hz": None,
            "raw_sample_peak_dbfs": round(20.0 * math.log10(max(peak, 1e-12)), 2),
            "raw_true_peak_dbtp": None,
            "final_true_peak_dbtp": None,
            "final_sample_peak_dbfs": round(20.0 * math.log10(max(peak * gain, 1e-12)), 2),
            "applied_gain_db": round(20.0 * math.log10(max(gain, 1e-12)), 2),
            "unclipped_overshoot_samples": sum(1 for v in floats if abs(v) > 1.0),
            "samples_per_channel": count // 2,
            "riff_format_tag": container_tag,
            "missing_restore_extras": True,
        }

    n_bytes = (len(proc.stdout) // 8) * 8
    audio = np.frombuffer(proc.stdout[:n_bytes], dtype=np.float32).reshape(-1, 2).astype(np.float64)
    n_samples = audio.shape[0]

    raw_sample_peak = float(np.max(np.abs(audio)) + 1e-12)
    raw_tp_lin = _measure_full_true_peak_lin(audio, np, signal)
    raw_tp_dbtp = float(20.0 * math.log10(raw_tp_lin))
    clipped_samples = int(np.sum(np.abs(audio) > 1.0))

    # Stage 2: Multi-window Spectral Cutoff & Low-Nyquist Classifier (safe down to 1-sample clips)
    codec_norm = (source_codec or "").strip().lower()
    is_lossless = codec_norm in LOSSLESS_SOURCE_CODECS
    if is_lossless:
        cutoff_hz, route_class = 20500.0, "class_b_bypass_ai"
    else:
        cutoff_hz, route_class = _classify_spectral_cutoff(audio, np, signal, source_sr=source_sr)

    # Stage 3: Preserve the decoded passband untouched unless severe low-bitrate (<12.5 kHz) pre-echo or severe (<0.50) phase cancellation is present
    preecho_scrubbed = False
    if route_class == "class_a_full_ai_bwe" and cutoff_hz < 12500.0 and n_samples >= 4096:
        cleaned = _scrub_percussive_preecho(audio, np, signal, ndimage)
        preecho_scrubbed = True
    else:
        cleaned = audio.copy()

    cleaned, sub_locked = _guard_subbass_phase(cleaned, np, signal)

    # Stage 4 & 5: Deterministic Music Codec Restoration + Audio-DLSS v4 Calibrated Anti-Bleed & Opus CELT Spatial Fusion
    mode_used = route_class
    bridged_codec = None
    missing_torch = False
    neural_error = None
    is_fullband_celt = (
        not is_lossless
        and route_class in {"class_b_bypass_ai", "class_c_natural_rolloff_bypass_ai"}
        and n_samples >= 4096
        and (
            codec_norm in {"opus", "vorbis"}
            or str(source_path).lower().endswith((".webm", ".opus", ".ogg"))
        )
    )
    if allow_neural and route_class == "class_a_full_ai_bwe" and cutoff_hz <= 18000.0 and n_samples >= 4096:
        try:
            import torch  # noqa: F401
        except ImportError:
            missing_torch = True
            mode_used = "dsp_24bit_no_torch"
        else:
            try:
                cleaned, used_engine, bridged_codec = _apply_audio_dlss_restoration(
                    cleaned,
                    cutoff_hz=cutoff_hz,
                    engine=engine,
                    source_bitrate=source_bitrate,
                    source_codec=source_codec,
                    np=np,
                    signal=signal,
                    ndimage=ndimage,
                )
                mode_used = f"neural_{used_engine}_dlss_24bit"
            except Exception as exc:
                neural_error = str(exc)
                mode_used = "dsp_24bit_fallback"
    elif is_fullband_celt:
        cleaned = _repair_fullband_lossy_hf(cleaned, np, signal, ndimage)
        mode_used = "dsp_opus_celt_spatial_24bit"

    # Stage 6: 4x-Oversampled Lookahead True-Peak De-Overshoot Limiter + 24-Bit TPDF Dither + 0x0001 WAV / FORM/AIFF
    scaled, lim_info = _true_peak_deovershoot(cleaned, float(ceiling_dbtp), np, signal, ndimage)
    post_tp_lin = _measure_full_true_peak_lin(scaled, np, signal)

    rng = np.random.default_rng(20261201)
    dither = (rng.random(scaled.shape) - rng.random(scaled.shape)) / 8388607.0
    quant = np.clip(np.round((scaled + dither) * 8388607.0), -8388608.0, 8388607.0).astype(np.int32)

    flat = quant.reshape(-1)
    if is_aiff:
        pcm24_be = (flat & 0xFFFFFF).astype(">u4").view(np.uint8).reshape(-1, 4)[:, 1:4].tobytes()
        write_form_pcm24_aiff(
            Path(output_path),
            pcm24_be,
            TARGET_SR,
            title,
            artist,
            genre=genre,
            thumbnail_path=Path(thumbnail_path) if thumbnail_path else None,
        )
    else:
        pcm24_le = (flat & 0xFFFFFF).astype("<u4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
        write_riff_pcm24_wav(Path(output_path), pcm24_le, TARGET_SR, title, artist)

    final_tp_dbtp = float(20.0 * math.log10(max(post_tp_lin, 1e-12)))
    return {
        "mode": mode_used,
        "route_class": route_class,
        "output_format": fmt,
        "pcm_codec": pcm_codec,
        "cutoff_hz": round(float(cutoff_hz), 1),
        "restored_top_hz": 20500.0 if mode_used.startswith("neural_") else round(float(cutoff_hz), 1),
        "codec_bridge": bridged_codec,
        "raw_sample_peak_dbfs": round(20.0 * math.log10(raw_sample_peak), 2),
        "raw_true_peak_dbtp": round(raw_tp_dbtp, 2),
        "final_true_peak_dbtp": round(final_tp_dbtp, 2),
        "applied_gain_db": round(-float(lim_info["max_reduction_db"]), 2),
        "unity_gain_fraction": round(float(lim_info["unity_fraction"]), 4),
        "unclipped_overshoot_samples": clipped_samples,
        "preecho_scrubbed": preecho_scrubbed,
        "subbass_locked": sub_locked,
        "samples_per_channel": int(n_samples),
        "riff_format_tag": container_tag,
        "peak_meter": "true_peak_4x",
        "neural_error": neural_error,
        "missing_restore_extras": missing_torch,
    }


def _measure_full_true_peak_lin(audio, np, signal) -> float:
    """Measure 4x polyphase oversampled true peak across 100% of the track in streaming chunks."""
    n = audio.shape[0]
    if n == 0:
        return 1e-12
    max_tp = float(np.max(np.abs(audio)) + 1e-12)
    if n < 32:
        return max_tp
    chunk = TARGET_SR * 30
    pad = 1024
    for start in range(0, n, chunk):
        end = min(n, start + chunk)
        lo = max(0, start - pad)
        hi = min(n, end + pad)
        seg_f32 = audio[lo:hi].astype(np.float32)
        up = signal.resample_poly(seg_f32, 4, 1, axis=0)
        trim_s = (start - lo) * 4
        trim_e = trim_s + (end - start) * 4
        seg_tp = float(np.max(np.abs(up[trim_s:trim_e])))
        if seg_tp > max_tp:
            max_tp = seg_tp
    return max(max_tp, 1e-12)


def _guard_subbass_phase(audio, np, signal) -> tuple:
    """Tighten out-of-phase sub-90 Hz stereo rumble only if low-end correlation is degraded (<0.92)."""
    if audio.shape[0] < 4096:
        return audio, False
    nyq = TARGET_SR / 2.0
    sos = signal.butter(4, 90.0 / nyq, btype="low", output="sos")
    lo_l = signal.sosfiltfilt(sos, audio[:, 0])
    lo_r = signal.sosfiltfilt(sos, audio[:, 1])
    denom = math.sqrt(float(np.sum(lo_l ** 2) * np.sum(lo_r ** 2)) + 1e-24)
    if denom < 1e-12:
        return audio, False
    corr = float(np.sum(lo_l * lo_r)) / denom
    if corr >= 0.50:
        return audio, False
    side_sub = 0.5 * (lo_l - lo_r)
    out = audio.copy()
    out[:, 0] -= side_sub
    out[:, 1] += side_sub
    return out, True


def _classify_spectral_cutoff(audio, np, signal, source_sr: int = None) -> tuple:
    """Classify track into Class A (<=18.0 kHz cutoff), Class B (>=19.5 kHz full-band), or Class C (natural rolloff)."""
    n = audio.shape[0]
    if n < 512:
        if source_sr and source_sr < 40000:
            return round(source_sr * 0.47, 1), "class_a_full_ai_bwe"
        return 20000.0, "class_b_bypass_ai"

    # Low sample-rate inputs (e.g., 22.05 kHz or 32 kHz MP3s) have a hard physical Nyquist ceiling
    nyquist_cap = float(source_sr) * 0.475 if (source_sr and source_sr < 40000) else None

    win_len = TARGET_SR * 20
    if n > win_len * 4:
        starts = [int(n * frac) for frac in (0.12, 0.30, 0.48, 0.66, 0.82)]
        scan = np.concatenate([audio[s : min(n, s + win_len)] for s in starts], axis=0)
    else:
        scan = audio

    mono = 0.5 * (scan[:, 0] + scan[:, 1])
    nperseg = min(4096, max(256, (len(mono) // 2) * 2))
    if nperseg > len(mono):
        nperseg = len(mono)
    noverlap = min(nperseg - 1, (nperseg * 3) // 4)

    f, _, Z = signal.stft(mono, fs=TARGET_SR, nperseg=nperseg, noverlap=noverlap)
    P = np.abs(Z) ** 2
    mid_band = (f >= 3000) & (f <= 10000)
    if not np.any(mid_band):
        return (nyquist_cap, "class_a_full_ai_bwe") if nyquist_cap else (20000.0, "class_b_bypass_ai")

    e_mid = 10.0 * np.log10(np.mean(P[mid_band, :], axis=0) + 1e-20)
    if e_mid.size == 0:
        return (nyquist_cap, "class_a_full_ai_bwe") if nyquist_cap else (20000.0, "class_b_bypass_ai")

    p90 = np.percentile(e_mid, 90)
    active = e_mid >= (p90 - 12.0)
    if np.sum(active) < 8:
        active = np.ones_like(e_mid, dtype=bool)
    P_act = P[:, active]

    bands_1k = {}
    for b in range(7, 22):
        mask = (f >= b * 1000) & (f < (b + 1) * 1000)
        if np.any(mask):
            band_e = np.mean(P_act[mask, :], axis=0)
            bands_1k[b] = float(10.0 * np.log10(np.percentile(band_e, 85) + 1e-20))
        else:
            bands_1k[b] = -160.0

    b_ref = float(np.median([bands_1k[8], bands_1k[9], bands_1k[10]]))

    fine_freqs = np.arange(8000, 21500, 250, dtype=np.float64)
    fine_db = np.zeros_like(fine_freqs)
    for idx, ff in enumerate(fine_freqs):
        m = (f >= ff) & (f < ff + 250)
        fine_db[idx] = float(10.0 * np.log10(np.percentile(np.mean(P_act[m, :], axis=0), 85) + 1e-20)) if np.any(m) else -160.0

    wall_b = None
    for b in range(8, 20):
        d1 = bands_1k[b] - bands_1k[b + 1]
        d2 = bands_1k[b] - bands_1k.get(b + 2, -160.0)
        upper_max = max((bands_1k[u] for u in range(b + 2, 22)), default=-160.0)
        if (d1 >= 14.0 or d2 >= 24.0) and upper_max <= min(b_ref - 36.0, -98.0):
            wall_b = b
            break

    if wall_b is not None:
        anchor_idx = max(0, int(((wall_b * 1000) - 500 - 8000) // 250))
        anchor_lvl = fine_db[anchor_idx]
        valid = fine_freqs[(fine_freqs >= wall_b * 1000 - 500) & (fine_freqs <= (wall_b + 2) * 1000) & (fine_db >= anchor_lvl - 9.0)]
        fc = float(np.max(valid)) + 250.0 if valid.size > 0 else float(wall_b * 1000 + 250.0)
    else:
        alive = fine_freqs[fine_db >= b_ref - 36.0]
        fc = float(np.max(alive)) if alive.size > 0 else 20000.0

    if nyquist_cap is not None and nyquist_cap < fc:
        fc = nyquist_cap
        return fc, "class_a_full_ai_bwe"

    if wall_b is not None and fc <= 18000.0:
        return fc, "class_a_full_ai_bwe"
    if fc <= 16500.0 and bands_1k[19] <= b_ref - 42.0:
        return fc, "class_a_full_ai_bwe"
    if fc >= 19250.0 and (bands_1k[14] - bands_1k[19]) <= 14.0:
        return fc, "class_b_bypass_ai"
    return fc, "class_c_natural_rolloff_bypass_ai"


def _scrub_percussive_preecho(audio, np, signal, ndimage):
    """Apply HPSS + 3GPP TS 26.445 slope-guarded pre-echo attenuation only to vertical drum transients."""
    n = audio.shape[0]
    chunk_len = TARGET_SR * 30
    if n <= chunk_len:
        return _scrub_chunk(audio, np, signal, ndimage)

    out = audio.copy()
    hop = TARGET_SR * 28
    ov = chunk_len - hop
    for start in range(0, n, hop):
        end = min(start + chunk_len, n)
        seg = _scrub_chunk(audio[start:end], np, signal, ndimage)
        if start == 0:
            out[:end] = seg
        else:
            blend_len = min(ov, end - start)
            fi = np.linspace(0.0, 1.0, blend_len)[:, None]
            out[start : start + blend_len] = out[start : start + blend_len] * (1.0 - fi) + seg[:blend_len] * fi
            if end > start + blend_len:
                out[start + blend_len : end] = seg[blend_len:]
        if end == n:
            break
    return out


def _scrub_chunk(chunk, np, signal, ndimage):
    length = chunk.shape[0]
    res = np.zeros_like(chunk)
    sub = max(1, int(0.0025 * TARGET_SR))
    for ch in range(2):
        ch_f32 = chunk[:, ch].astype(np.float32)
        _, _, Z = signal.stft(ch_f32, fs=TARGET_SR, nperseg=1024, noverlap=768)
        mag = np.abs(Z)
        H = ndimage.median_filter(mag, size=(1, 9))
        P = ndimage.median_filter(mag, size=(9, 1))
        M_H = (H ** 2) / (H ** 2 + P ** 2 + 1e-18)
        _, x_H = signal.istft(Z * M_H, fs=TARGET_SR, nperseg=1024, noverlap=768)
        _, x_P = signal.istft(Z * (1.0 - M_H), fs=TARGET_SR, nperseg=1024, noverlap=768)
        x_H = x_H[:length]
        x_P = x_P[:length]

        n_sub = len(x_P) // sub
        if n_sub > 16:
            e_sub = np.mean(x_P[: n_sub * sub].reshape(n_sub, sub) ** 2, axis=1) + 1e-18
            gains = np.ones(len(x_P), dtype=np.float64)
            csum = np.concatenate(([0.0], np.cumsum(e_sub, dtype=np.float64)))
            idx = np.arange(14, n_sub - 2)
            pre_mean = (csum[idx - 1] - csum[idx - 6]) / 5.0
            prev_floor = (csum[idx - 7] - csum[idx - 14]) / 7.0
            slope = e_sub[idx - 1] - e_sub[idx - 4]
            hits = idx[(e_sub[idx] > 16.0 * pre_mean) & (slope >= 0.0)]
            for i in hits:
                pf = float(prev_floor[i - 14])
                for k in range(i - 6, i):
                    gk = max(0.04, min(1.0, math.sqrt(pf / float(e_sub[k]))))
                    gains[k * sub : (k + 1) * sub] = gk
            gains = np.convolve(gains, np.ones(8) / 8.0, mode="same")
            res[:, ch] = x_H + x_P * gains
        else:
            res[:, ch] = chunk[:, ch]
    return res


def _align_sample_exact(ref_np, cand_np, np, signal, max_lag: int = 2048):
    """Sample-align cand_np to ref_np via FFT cross-correlation over the first 8 seconds."""
    n = len(ref_np)
    if n <= 2 * max_lag + 64:
        out = np.zeros_like(ref_np)
        m = min(n, len(cand_np))
        out[:m] = cand_np[:m]
        return out
    use_len = min(TARGET_SR * 8, n - 2 * max_lag)
    r_mono = ref_np.mean(axis=1)[max_lag : max_lag + use_len]
    y_mono = np.zeros(use_len + 2 * max_lag, dtype=np.float64)
    cm = cand_np.mean(axis=1)[: use_len + 2 * max_lag]
    y_mono[: len(cm)] = cm
    corr = signal.correlate(y_mono, r_mono, mode="valid", method="fft")
    lag = int(np.argmax(corr)) - max_lag
    out = np.zeros_like(ref_np)
    src = cand_np[lag:] if lag >= 0 else cand_np
    dst = 0 if lag >= 0 else -lag
    m = min(len(src), n - dst)
    out[dst : dst + m] = src[:m]
    return out


def _true_peak_envelope_per_sample(audio, np, signal) -> Any:
    """Compute exact 4x polyphase true-peak per stereo frame in streaming 30s chunks."""
    n = audio.shape[0]
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    sp = np.max(np.abs(audio), axis=1).astype(np.float64)
    if n < 32:
        return sp
    env = np.empty(n, dtype=np.float64)
    chunk = TARGET_SR * 30
    pad = 512
    for start in range(0, n, chunk):
        end = min(n, start + chunk)
        lo = max(0, start - pad)
        hi = min(n, end + pad)
        up = signal.resample_poly(audio[lo:hi].astype(np.float32), 4, 1, axis=0)
        ts = (start - lo) * 4
        te = ts + (end - start) * 4
        seg = np.max(np.abs(up[ts:te]), axis=1)
        env[start:end] = seg.reshape(-1, 4).max(axis=1)
    return np.maximum(env, sp)


def _attenuation_curve(a_req, look: int, tau_samples: float, release_floor: float, np, ndimage):
    """Hold -> closed-form exponential release landing on exact unity -> Hann lookahead smoothing."""
    h = max(1, look // 2)
    out = np.zeros_like(a_req)
    if not np.any(a_req > 0):
        return out
    span = int(math.ceil(tau_samples * math.log((float(a_req.max()) + release_floor) / release_floor))) + 2
    m = a_req > 0
    d_m = np.diff(np.concatenate(([0], m.astype(np.int8), [0])))
    s = np.maximum(np.flatnonzero(d_m == 1) - (2 * h + 1), 0)
    e = np.minimum(np.flatnonzero(d_m == -1) + (h + span + 2 * h + 1), len(a_req))
    new = np.concatenate(([True], s[1:] > np.maximum.accumulate(e)[:-1]))
    gs = s[new]
    ge = np.maximum.reduceat(e, np.flatnonzero(new))
    lens = ge - gs
    starts = np.repeat(gs - np.concatenate(([0], np.cumsum(lens)[:-1])), lens)
    ii = starts + np.arange(lens.sum())

    seg = a_req[ii]
    held = ndimage.maximum_filter1d(seg, size=2 * h + 1, mode="constant")
    t = np.arange(len(seg), dtype=np.float64) * (-1.0 / tau_samples)
    u = np.exp(np.maximum.accumulate(np.log(held + release_floor) - t) + t)
    d = np.maximum(u - release_floor, 0.0)
    d[d < 1e-9] = 0.0
    win = np.hanning(2 * h + 3)[1:-1]
    win /= win.sum()
    sm = ndimage.convolve1d(d, win, mode="constant")
    sm[sm < 1e-12] = 0.0
    out[ii] = np.maximum(sm, seg)
    return out


def _true_peak_deovershoot(audio, ceiling_dbtp: float, np, signal, ndimage) -> tuple:
    """Zero-pumping 4x-oversampled lookahead true-peak de-overshoot limiter preserving studio loudness."""
    n = audio.shape[0]
    ceil = (10.0 ** (ceiling_dbtp / 20.0)) * 0.995
    if n < 32:
        pk = float(np.max(np.abs(audio)) + 1e-12)
        g = min(1.0, ceil / pk)
        return audio * g, {"unity_fraction": 1.0 if g >= 1.0 else 0.0, "max_reduction_db": -20.0 * math.log10(max(g, 1e-12))}

    look = max(2, int(round(0.0015 * TARGET_SR)))
    tau = 0.020 * TARGET_SR
    release_floor = 0.004

    env = _true_peak_envelope_per_sample(audio, np, signal)
    a_req = np.clip(1.0 - ceil / np.maximum(env, 1e-12), 0.0, None)
    if not np.any(a_req > 0):
        return audio.copy(), {"unity_fraction": 1.0, "max_reduction_db": 0.0}

    atten = _attenuation_curve(a_req, look, tau, release_floor, np, ndimage)
    y = audio * (1.0 - atten)[:, None]

    env2 = _true_peak_envelope_per_sample(y, np, signal)
    if float(env2.max()) > ceil:
        extra = np.clip(1.0 - ceil / np.maximum(env2, 1e-12), 0.0, None)
        a_req2 = 1.0 - (1.0 - a_req) * (1.0 - extra)
        atten = _attenuation_curve(a_req2, look, tau, release_floor, np, ndimage)
        y = audio * (1.0 - atten)[:, None]
        env3 = _true_peak_envelope_per_sample(y, np, signal)
        m3 = float(env3.max())
        if m3 > ceil:
            y = y * (ceil / m3)

    touched = atten > 0
    max_gr = float(-20.0 * math.log10(max(1.0 - float(atten.max()), 1e-6))) if np.any(touched) else 0.0
    return y, {"unity_fraction": float(1.0 - np.mean(touched)), "max_reduction_db": max_gr}


def _codec_domain_bridge(raw_audio, target_bitrate: str, np, signal):
    """Generate a sample-aligned dual-channel stereo LAME conditioning copy for cue-free synthetic inputs."""
    with tempfile.TemporaryDirectory(prefix="formydj-bridge-") as td:
        mp3_path = Path(td) / "cond.mp3"
        enc = subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "f32le", "-ar", str(TARGET_SR), "-ac", "2", "-i", "pipe:0",
                "-c:a", "libmp3lame", "-joint_stereo", "0", "-b:a", target_bitrate, str(mp3_path),
            ],
            input=raw_audio.astype(np.float32).tobytes(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if enc.returncode != 0:
            return raw_audio
        dec = subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-i", str(mp3_path), "-f", "f32le", "-ar", str(TARGET_SR), "-ac", "2", "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if dec.returncode != 0 or len(dec.stdout) < 8:
            return raw_audio
        nb = (len(dec.stdout) // 8) * 8
        cond = np.frombuffer(dec.stdout[:nb], dtype=np.float32).reshape(-1, 2).astype(np.float64)
        return _align_sample_exact(raw_audio, cond, np, signal)


def _apply_audio_dlss_restoration(
    raw_audio,
    cutoff_hz: float,
    engine: str,
    source_bitrate: int,
    source_codec: str,
    np,
    signal,
    ndimage,
) -> tuple:
    """Run deterministic 44.1 kHz neural music restoration + v3 Audio-DLSS calibrated fusion."""
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    has_gpu = torch.cuda.is_available() or (hasattr(torch.backends, "mps") and torch.backends.mps.is_available())
    chosen = engine.lower() if engine else "auto"
    if chosen == "auto":
        chosen = "apollo" if has_gpu else "mpascnet"

    bridged_br = None
    if chosen == "apollo":
        # Run direct Apollo first to preserve native stereo image and avoid double-codec degradation.
        pred = _infer_apollo_stereo(raw_audio, torch, nn, F, np)
        # Fallback to dual-channel stereo LAME conditioning ONLY if input is a synthetic brickwall lowpass
        # lacking codec quantization cues (where direct Apollo adds negligible >fc energy).
        probe_len = min(len(raw_audio), TARGET_SR * 20)
        if probe_len >= 4096 and cutoff_hz < 18500.0:
            fp, pr_psd = signal.welch(raw_audio[:probe_len].mean(axis=1), TARGET_SR, nperseg=min(4096, probe_len))
            _, pp_psd = signal.welch(pred[:probe_len].mean(axis=1), TARGET_SR, nperseg=min(4096, probe_len))
            up_m = (fp >= max(2500.0, cutoff_hz - 2500.0)) & (fp < cutoff_hz - 300.0)
            hi_m = (fp >= cutoff_hz + 350.0) & (fp <= 19800.0)
            if np.any(up_m) and np.any(hi_m):
                up_db = 10.0 * math.log10(float(np.mean(pr_psd[up_m])) + 1e-24)
                hi_db = 10.0 * math.log10(float(np.mean(pp_psd[hi_m])) + 1e-24)
                if hi_db < up_db - 28.0:
                    bridged_br = "96k" if cutoff_hz <= 14800.0 else "128k"
                    cond_audio = _codec_domain_bridge(raw_audio, bridged_br, np, signal)
                    pred = _infer_apollo_stereo(cond_audio, torch, nn, F, np)
    else:
        pred = _infer_mpascnet_stereo(raw_audio, torch, nn, F, np)

    if not np.all(np.isfinite(pred)):
        raise RuntimeError("Neural high-band prediction produced non-finite samples")

    fused = _anti_bleed_dlss_fuse(raw_audio, pred, cutoff_hz=cutoff_hz, np=np, signal=signal, ndimage=ndimage)
    return fused, chosen, bridged_br


def _detect_predroop_edge(raw_audio, fallback_fc: float, np, signal, ndimage) -> tuple:
    """Estimate (f_cut, f_predroop) of a lossy source from its own spectrum without reference."""
    nfft = min(8192, max(512, (len(raw_audio) // 2) * 2))
    if len(raw_audio) < 8192:
        return float(fallback_fc), max(2500.0, float(fallback_fc) - 250.0)
    f, p = signal.welch(raw_audio.mean(axis=1), TARGET_SR, nperseg=nfft)
    db_s = ndimage.uniform_filter1d(10.0 * np.log10(p + 1e-30), 3)
    df = float(f[1] - f[0])
    k = max(1, int(1000.0 / df))
    drop = db_s[:-k] - db_s[k:]
    cand = np.flatnonzero((f[:-k] > 9500.0) & (f[:-k] < 20500.0))
    if cand.size == 0:
        return float(fallback_fc), max(2500.0, float(fallback_fc) - 250.0)
    f_mid = float(f[cand[int(np.argmax(drop[cand]))] + k // 2])
    f_cut = float(fallback_fc)
    dev = np.zeros_like(db_s)
    for _ in range(2):
        fit = (f >= f_mid - 2500.0) & (f <= f_mid - 600.0)
        if int(np.sum(fit)) < 4:
            return float(fallback_fc), max(2500.0, float(fallback_fc) - 250.0)
        dev = db_s - np.polyval(np.polyfit(f[fit], db_s[fit], 1), f)
        scan = np.flatnonzero((f > f_mid - 600.0) & (f < f_mid + 1500.0))
        below = scan[dev[scan] < -10.0]
        f_cut = float(f[below[0]]) if below.size else float(f_mid)
        f_mid = f_cut
    idx = int(np.searchsorted(f, f_cut))
    while idx > 0 and dev[idx] < -0.5:
        idx -= 1
    return f_cut, float(f[idx])


def _match_hf_stereo_width(E, Zr, f, f_xover: float, np, ndimage):
    """Continue observed pre-droop Side/Mid stereo width across >f_xover while keeping L/R rho >= 0.30."""
    obs = (f >= f_xover - 1800.0) & (f < f_xover - 300.0)
    if int(np.sum(obs)) < 2:
        return E
    smooth_frames = 35
    Mr = 0.5 * (Zr[0, obs] + Zr[1, obs])
    Sr = 0.5 * (Zr[0, obs] - Zr[1, obs])
    pm_o = np.maximum(ndimage.uniform_filter1d((np.abs(Mr) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
    ps_o = np.maximum(ndimage.uniform_filter1d((np.abs(Sr) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
    r_obs_db = 10.0 * np.log10((ps_o + 1e-20) / (pm_o + 1e-20))
    trk_db = 10.0 * np.log10((ps_o.sum() + 1e-20) / (pm_o.sum() + 1e-20))
    quiet = (pm_o + ps_o) < 1e-4 * np.median(pm_o + ps_o + 1e-30)
    r_obs_db = np.where(quiet, trk_db, r_obs_db)
    f_obs_c = float(f[obs].mean())
    rho_min = 0.30
    r_cap_db = 10.0 * math.log10((1.0 - rho_min) / (1.0 + rho_min))

    edges = np.append(np.arange(f_xover, f[-1], 750.0), f[-1] + 1.0)
    bands = [(f >= a) & (f < b) for a, b in zip(edges[:-1], edges[1:])]
    bands = [b for b in bands if int(np.sum(b)) >= 1]
    M = 0.5 * (E[0] + E[1])
    S = 0.5 * (E[0] - E[1])
    rng = np.random.default_rng(20261202)
    rot = np.exp(1j * rng.uniform(0.0, 2.0 * math.pi, size=(len(f), 1)))
    M_out, S_out = M.copy(), S.copy()
    for b in bands:
        fb = float(f[b].mean())
        tgt_db = np.minimum(r_obs_db - 0.45 * (fb - f_obs_c) / 1000.0, r_cap_db)
        pm = np.maximum(ndimage.uniform_filter1d((np.abs(M[b]) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
        ps = np.maximum(ndimage.uniform_filter1d((np.abs(S[b]) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
        p = pm + ps
        cur_db = 10.0 * np.log10((ps + 1e-30) / (pm + 1e-30))
        R = 10.0 ** (np.maximum(tgt_db, cur_db + 0.20 * (tgt_db - cur_db)) / 10.0)
        pm_t, ps_t = p / (1.0 + R), p * R / (1.0 + R)
        gm = np.sqrt(np.maximum(pm_t, 0.0) / (pm + 1e-30))
        gs = np.minimum(np.sqrt(np.maximum(ps_t, 0.0) / (ps + 1e-30)), 10.0 ** (9.0 / 20.0))
        deficit = np.maximum(ps_t - ps * (gs ** 2), 0.0)
        gd = np.sqrt(deficit / (pm + 1e-30))
        valid = p > 1e-18
        gm, gs, gd = np.where(valid, gm, 1.0), np.where(valid, gs, 1.0), np.where(valid, gd, 0.0)
        M_out[b] = M[b] * gm[None]
        S_out[b] = S[b] * gs[None] + (M[b] * rot[b]) * gd[None]
    return np.stack([M_out + S_out, M_out - S_out])


def _match_fullband_stereo_width(E, Zr, f, f_xover: float, np, ndimage):
    """Restore >15.2 kHz Opus CELT Intensity-Stereo width via zero-OLA-loss 90-deg quadrature Mid/Side synthesis."""
    obs = (f >= 11500.0) & (f < 15000.0)
    if int(np.sum(obs)) < 2:
        return E
    smooth_frames = 35
    Mr = 0.5 * (Zr[0, obs] + Zr[1, obs])
    Sr = 0.5 * (Zr[0, obs] - Zr[1, obs])
    pm_o = np.maximum(ndimage.uniform_filter1d((np.abs(Mr) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
    ps_o = np.maximum(ndimage.uniform_filter1d((np.abs(Sr) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
    r_obs_db = 10.0 * np.log10((ps_o + 1e-20) / (pm_o + 1e-20))
    trk_db = 10.0 * np.log10((ps_o.sum() + 1e-20) / (pm_o.sum() + 1e-20))
    quiet = (pm_o + ps_o) < 1e-4 * np.median(pm_o + ps_o + 1e-30)
    r_obs_db = np.where(quiet, trk_db, r_obs_db)
    f_obs_c = float(f[obs].mean())
    rho_min = 0.30
    r_cap_db = 10.0 * math.log10((1.0 - rho_min) / (1.0 + rho_min))

    edges = np.append(np.arange(f_xover, f[-1], 750.0), f[-1] + 1.0)
    bands = [(f >= a) & (f < b) for a, b in zip(edges[:-1], edges[1:])]
    bands = [b for b in bands if int(np.sum(b)) >= 1]
    M = 0.5 * (E[0] + E[1])
    S = 0.5 * (E[0] - E[1])
    M_out, S_out = M.copy(), S.copy()

    for b_idx, b in enumerate(bands):
        fb = float(f[b].mean())
        tgt_db = np.minimum(r_obs_db - 0.55 * (fb - f_obs_c) / 1000.0, r_cap_db)
        pm = np.maximum(ndimage.uniform_filter1d((np.abs(M[b]) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
        ps = np.maximum(ndimage.uniform_filter1d((np.abs(S[b]) ** 2).sum(0), smooth_frames, mode="nearest"), 0.0)
        p = pm + ps
        cur_db = 10.0 * np.log10((ps + 1e-30) / (pm + 1e-30))
        R = 10.0 ** (np.maximum(tgt_db, cur_db + 0.35 * (tgt_db - cur_db)) / 10.0)
        pm_t, ps_t = p / (1.0 + R), p * R / (1.0 + R)
        gm = np.sqrt(np.maximum(pm_t, 0.0) / (pm + 1e-30))
        gs = np.minimum(np.sqrt(np.maximum(ps_t, 0.0) / (ps + 1e-30)), 10.0 ** (6.0 / 20.0))
        deficit = np.maximum(ps_t - ps * (gs ** 2), 0.0)
        gd = np.sqrt(deficit / (pm + 1e-30))
        valid = p > 1e-18
        gm, gs, gd = np.where(valid, gm, 1.0), np.where(valid, gs, 1.0), np.where(valid, gd, 0.0)
        quad_sign = 1j if (b_idx % 2 == 0) else -1j
        M_out[b] = M[b] * gm[None]
        S_out[b] = S[b] * gs[None] + (quad_sign * M[b]) * gd[None]
    return np.stack([M_out + S_out, M_out - S_out])


def _repair_fullband_lossy_hf(audio, np, signal, ndimage):
    """Repair RFC 6716 Opus CELT Intensity-Stereo collapse & quiet spectral-folding bleed >15.2 kHz."""
    n = len(audio)
    if n < 2048:
        return audio.copy()

    edge = 15200.0
    hop = 128
    step = (16 * TARGET_SR // hop) * hop
    context = 320 * hop

    def _ss(x):
        x = np.clip(x, 0.0, 1.0)
        return x * x * (3.0 - 2.0 * x)

    def _pdb(p):
        return 10.0 * np.log10(np.maximum(p, 1e-20))

    # Full-track pre-folding [12.5..15.1 kHz] quiet-frame gate (uncorrupted by Opus eBand-20 spectral folding)
    if n >= 4096:
        fq, _, zq = signal.stft(audio.T.astype(np.float32, copy=False), fs=TARGET_SR, nperseg=2048, noverlap=1536)
        cue_b = (fq >= 12500.0) & (fq < 15100.0)
        p_cue = np.maximum(
            ndimage.uniform_filter1d((np.abs(zq[:, cue_b].mean(0)) ** 2).mean(axis=0), 5, mode="nearest"),
            0.0,
        )
        e_cue = _pdb(p_cue)
        act_cue = e_cue > max(float(np.max(e_cue)) - 65.0, -155.0)
        if int(np.count_nonzero(act_cue)) >= 10:
            c_lo, c_hi = np.percentile(e_cue[act_cue], [30, 70])
            g_cue = _ss((c_hi - e_cue) / max(float(c_hi - c_lo), 3.0))
            taper_q = _ss((fq - 15800.0) / 700.0)
            gain_q = 10.0 ** (-13.5 * taper_q[:, None] * g_cue[None, :] / 20.0)
            res_q = signal.istft(zq * (gain_q - 1.0)[None], fs=TARGET_SR, nperseg=2048, noverlap=1536)[1].T[:n]
            q_taps = min(1025, max(65, ((n // 3) * 2) + 1))
            hp_q = signal.firwin(q_taps, 15900.0, pass_zero=False, fs=TARGET_SR, window=("kaiser", 8.5))
            work = audio + signal.oaconvolve(res_q, hp_q[:, None], mode="same", axes=0)
        else:
            work = audio.copy()
    else:
        work = audio.copy()

    def _process_chunk(chunk):
        n_fft = 512
        freqs, _, Z = signal.stft(chunk.T.astype(np.float32, copy=False), TARGET_SR, nperseg=n_fft, noverlap=n_fft - hop)
        E_spatial = _match_fullband_stereo_width(Z, Z, freqs, edge, np, ndimage)
        E_clean = _suppress_hf_birdies(E_spatial, freqs, edge, hop, np, ndimage)
        top = 1.0 - _ss((freqs - 20450.0) / 450.0)
        E_clean = E_clean * top[None, :, None]
        replacement = signal.istft(E_clean, TARGET_SR, nperseg=n_fft, noverlap=n_fft - hop)[1].T[: len(chunk)]
        numtaps = min(1025, max(65, ((len(chunk) // 3) * 2) + 1))
        h_lp = signal.firwin(numtaps, edge, window=("kaiser", 9.0), fs=TARGET_SR)
        h_hp = -h_lp
        h_hp[numtaps // 2] += 1.0
        return chunk + signal.oaconvolve(replacement - chunk, h_hp[:, None], mode="same", axes=0)

    if n <= step + 2 * context:
        return _process_chunk(work)

    out = np.empty_like(work, dtype=np.float64)
    for start in range(0, n, step):
        end = min(start + step, n)
        left = max(0, start - context)
        right = min(n, end + context)
        blk = _process_chunk(work[left:right])
        out[start:end] = blk[start - left : end - left]
    return out


def _suppress_hf_birdies(E, f, f_lo: float, hop: int, np, ndimage):
    """Subtract stationary narrowband tonal whistles ('birdies') above f_lo while preserving hi-hat transients."""
    sel = np.flatnonzero(f >= f_lo)
    T = E.shape[-1]
    if sel.size < 9 or T < 8:
        return E
    P = (np.abs(E[:, sel]) ** 2).sum(0).astype(np.float64)
    bl = max(8, int(1.0 * TARGET_SR / hop))
    nb = max(1, T // bl)
    Q = np.percentile(P[:, : nb * bl].reshape(len(sel), nb, bl), 20.0, axis=2)
    base = ndimage.median_filter(Q, size=(9, 1), mode="nearest")
    tonal = Q > base * (10.0 ** (6.0 / 10.0))
    tonal = ndimage.binary_dilation(tonal, structure=np.ones((3, 1), bool)) & (Q > base * (10.0 ** (2.0 / 10.0)))
    if not np.any(tonal):
        return E
    tone = np.where(tonal, np.maximum(Q - base, 0.0), 0.0)
    centers = (np.arange(nb) + 0.5) * bl
    tone_t = np.stack([np.interp(np.arange(T), centers, row) for row in tone])
    g2 = np.maximum(1.0 - tone_t / (P + 1e-30), 10.0 ** (-30.0 / 10.0))
    g = np.sqrt(ndimage.uniform_filter1d(g2, 5, axis=1, mode="nearest"))
    g = np.where(tone_t > 0, g, 1.0)
    out = E.copy()
    out[:, sel] = E[:, sel] * g[None].astype(E.real.dtype)
    return out


def _calibrate_dlss_chunk(raw, pred, edge: float, np, signal, ndimage):
    """Calibrate high-band neural prediction on one context-padded chunk and fuse via complementary FIR."""
    n_fft = 512
    hop = 128

    def _ss(x):
        x = np.clip(x, 0.0, 1.0)
        return x * x * (3.0 - 2.0 * x)

    def _pdb(p):
        return 10.0 * np.log10(np.maximum(p, 1e-20))

    freqs, _, source = signal.stft(raw.T.astype(np.float32, copy=False), TARGET_SR, nperseg=n_fft, noverlap=n_fft - hop)
    _, _, neural = signal.stft(pred.T.astype(np.float32, copy=False), TARGET_SR, nperseg=n_fft, noverlap=n_fft - hop)

    fit = (freqs >= max(2500.0, edge - 4400.0)) & (freqs <= edge - 150.0)
    if int(np.sum(fit)) < 8:
        return raw.copy()

    power = (np.abs(source[:, fit]) ** 2).mean(0)
    mag = np.sqrt(np.maximum(power, 0.0))
    harm = ndimage.median_filter(mag, size=(1, 35))
    perc = ndimage.median_filter(mag, size=(9, 1))
    p_share = (perc ** 2) / np.maximum(harm ** 2 + perc ** 2, 1e-20)

    n_split = min(8, int(np.sum(fit)))
    source_bands = np.array_split(np.arange(int(np.sum(fit))), n_split)
    centers = np.array([freqs[fit][b].mean() for b in source_bands])
    offsets = (centers - centers[-1]) / 1000.0
    delta = (freqs[:, None] - centers[-1]) / 1000.0
    tilt_w = offsets - offsets.mean()
    edge_k = min(4, n_split)
    edge_w = offsets[-edge_k:] - offsets[-edge_k:].mean()

    win_slow = min(301, max(9, source.shape[-1] | 1))
    target_slow = np.zeros_like(neural[0].real)
    target_fast = np.zeros_like(neural[0].real)
    perc_anchor_fast = np.zeros_like(target_slow[0])
    perc_anchor_slow = np.zeros_like(target_slow[0])
    tot_anchor_slow = np.zeros_like(target_slow[0])

    for idx_s, share in enumerate((p_share, 1.0 - p_share)):
        bands = np.stack([(power[b] * share[b]).mean(0) for b in source_bands])
        stable = _pdb(ndimage.uniform_filter1d(bands, win_slow, axis=-1, mode="nearest"))
        slope_broad = (tilt_w[:, None] * stable).sum(0) / ((tilt_w ** 2).sum() + 1e-12)
        slope_edge = (edge_w[:, None] * stable[-edge_k:]).sum(0) / ((edge_w ** 2).sum() + 1e-12)
        max_s = -0.4 if idx_s == 0 else -3.4
        slope = np.clip(0.40 * slope_broad + 0.60 * slope_edge, -14.0, max_s)
        if n_split >= 2:
            last_slope = (stable[-1] - stable[-2]) / (offsets[-1] - offsets[-2] + 1e-9)
        else:
            last_slope = slope
        air_max = 1.2 if idx_s == 0 else -1.0
        air_tilt = np.clip(0.55 * (last_slope - slope + 0.25), -3.2, air_max)
        level = np.minimum(0.0, slope * delta + air_tilt * np.maximum(delta - 1.6, 0.0))
        gain = 10.0 ** (np.clip(level, -75.0, 0.0) / 10.0)
        anc_fast = ndimage.uniform_filter1d(bands[-1], 3, mode="nearest")
        anc_slow = ndimage.uniform_filter1d(bands[-1], win_slow, mode="nearest")
        target_fast += gain * anc_fast
        target_slow += gain * anc_slow
        tot_anchor_slow += anc_slow
        if idx_s == 0:
            perc_anchor_fast = anc_fast
            perc_anchor_slow = anc_slow

    use = (freqs >= edge + 150.0) & (freqs <= 20400.0)
    if not np.any(use):
        return raw.copy()
    p_neural = (np.abs(neural) ** 2).mean(0)
    p_neural_f = ndimage.uniform_filter1d(p_neural, 5, axis=0, mode="nearest")

    smooth = lambda a, fr: ndimage.uniform_filter1d(a, fr, axis=-1, mode="nearest")
    pooled_pred = smooth(p_neural_f, win_slow)
    base_db = np.clip(_pdb(target_slow) - _pdb(pooled_pred), -14.0, 12.0)

    x_env = np.sqrt(np.maximum(target_fast[use].mean(axis=0), 0.0))
    y_env = np.sqrt(np.maximum(p_neural_f[use].mean(axis=0), 0.0))
    cx, cy = smooth(x_env, win_slow), smooth(y_env, win_slow)
    cov = smooth(x_env * y_env, win_slow) - cx * cy
    vx = np.maximum(smooth(x_env * x_env, win_slow) - cx * cx, 0.0)
    vy = np.maximum(smooth(y_env * y_env, win_slow) - cy * cy, 0.0)
    agreement = _ss((cov / np.sqrt(vx * vy + 1e-24) - 0.30) / 0.45)

    dev_db = _pdb(smooth(target_fast, 3)) - _pdb(smooth(p_neural_f, 3)) - base_db
    anc_db_slow = _pdb(tot_anchor_slow)
    confidence = _ss((anc_db_slow + 98.0) / 22.0)

    calibrated_db = base_db + 0.25 * agreement * np.clip(dev_db, -12.0, 6.0)
    gain_db = confidence * calibrated_db + (1.0 - confidence) * (-6.0)

    boost_limit = 11.5 - 3.2 * _ss((freqs[:, None] - (edge + 1500.0)) / 1400.0)
    final_gain_db = np.minimum(gain_db, boost_limit) - 0.55

    perc_inst_db = _pdb(perc_anchor_fast)
    perc_slow_db = _pdb(perc_anchor_slow)
    dip_between_hits = _ss((perc_slow_db - perc_inst_db - 0.5) / 3.5)
    p35_perc = float(np.percentile(perc_inst_db, 35))
    quiet_perc = 1.0 - _ss((perc_inst_db - p35_perc) / 6.0)
    bleed_guard = ndimage.uniform_filter1d(np.maximum(dip_between_hits, quiet_perc), 3, mode="nearest")

    inst_cap_db = _pdb(smooth(target_fast, 3)) - _pdb(smooth(p_neural_f, 3)) - 4.2 * bleed_guard[None]
    capped_gain_db = ndimage.uniform_filter1d(
        bleed_guard[None] * np.minimum(final_gain_db, inst_cap_db) + (1.0 - bleed_guard[None]) * final_gain_db,
        3,
        axis=-1,
        mode="nearest",
    )

    p_input = (np.abs(source) ** 2).sum(axis=1).mean(axis=0)
    gate = _ss((_pdb(p_input) + 92.0) / 16.0)
    top = 1.0 - _ss((freqs - 20450.0) / 450.0)
    amp = (10.0 ** (capped_gain_db / 20.0)) * gate[None] * top[:, None]

    E_scaled = neural * amp[None]
    E_spatial = _match_hf_stereo_width(E_scaled, source, freqs, edge, np, ndimage)
    E_clean = _suppress_hf_birdies(E_spatial, freqs, edge, hop, np, ndimage)

    p_after = np.maximum((np.abs(E_clean) ** 2).mean(0), 1e-24)
    max_quiet_pwr = np.maximum(smooth(target_fast, 3), 0.0) * (10.0 ** (-3.2 / 10.0))
    ratio_q = np.minimum(1.0, np.sqrt(max_quiet_pwr / p_after))
    post_clamp = 1.0 - bleed_guard[None] * (1.0 - ratio_q)
    E_clean = E_clean * ndimage.uniform_filter1d(post_clamp, 3, axis=-1, mode="nearest")[None]

    syn_share = _ss((freqs - (edge + 40.0)) / 260.0)
    corrected = source * (1.0 - syn_share[:, None]) + E_clean * syn_share[:, None]
    replacement = signal.istft(corrected, TARGET_SR, nperseg=n_fft, noverlap=n_fft - hop)[1].T[: len(raw)]

    numtaps = min(1025, max(65, ((len(raw) // 3) * 2) + 1))
    h_lp = signal.firwin(numtaps, edge, window=("kaiser", 9.0), fs=TARGET_SR)
    h_hp = -h_lp
    h_hp[numtaps // 2] += 1.0
    return raw + signal.oaconvolve(replacement - raw, h_hp[:, None], mode="same", axes=0)


def _anti_bleed_dlss_fuse(raw_audio, neural_pred, cutoff_hz: float, np, signal, ndimage):
    """v3 Audio-DLSS fusion: HPSS slope calibration, percussive anti-bleed guard, Mid/Side width continuity,
    birdie suppression, and 1025-tap exact complementary linear-phase FIR crossover."""
    n = min(len(raw_audio), len(neural_pred))
    raw = raw_audio[:n]
    pred = neural_pred[:n]
    fc = float(cutoff_hz)

    if n < 1024 or fc >= 19250.0 or (20500.0 - fc) < 800.0:
        return raw.copy()

    f_cut, f_predroop = _detect_predroop_edge(raw, fc, np, signal, ndimage)
    edge = float(np.clip(min(f_predroop - 120.0, f_cut - 220.0), 3000.0, 18900.0))

    hop = 128
    step = (16 * TARGET_SR // hop) * hop
    context = 320 * hop
    if n <= step + 2 * context:
        return _calibrate_dlss_chunk(raw, pred, edge, np, signal, ndimage)

    out = np.empty_like(raw, dtype=np.float64)
    for start in range(0, n, step):
        end = min(start + step, n)
        left = max(0, start - context)
        right = min(n, end + context)
        blk = _calibrate_dlss_chunk(raw[left:right], pred[left:right], edge, np, signal, ndimage)
        out[start:end] = blk[start - left : end - left]
    return out


_CACHED_APOLLO = None
_CACHED_MPASCNET = None


class _IgnoredMetadata:
    """Inert placeholder allowing weights_only=True deserialization of official Apollo checkpoint metadata."""


def _infer_apollo_stereo(audio_np, torch, nn, F, np):
    """Run fast batched 4s-chunked stereo 44.1 kHz Apollo inference with exact frame preservation."""
    weights_path = ensure_apollo_weights()
    model, device = _load_apollo_model(weights_path, torch, nn, F)

    n = len(audio_np)
    chunk = int(4.0 * TARGET_SR)
    pad = int(0.5 * TARGET_SR)
    ov = int(0.5 * TARGET_SR)
    hop = chunk - ov

    xt = torch.from_numpy(audio_np.T.astype(np.float32).copy()).unsqueeze(0)
    if n <= chunk + 2 * pad:
        with torch.no_grad():
            return model.infer_waveform(xt, device).squeeze(0).cpu().numpy().T.astype(np.float64)

    out = np.zeros((n, 2), dtype=np.float64)
    wsum = np.zeros((n, 1), dtype=np.float64)
    win_c = np.ones((chunk, 1), dtype=np.float64)
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, ov))[:, None]
    win_c[:ov] = ramp
    win_c[-ov:] = ramp[::-1]

    # Collect uniform-length padded windows for batched GPU execution (up to 4 chunks = 8 stereo channels/pass)
    full_win = chunk + 2 * pad
    xt_pad = F.pad(xt, (pad, pad), mode="reflect")
    starts = []
    for s in range(0, n, hop):
        e = min(n, s + chunk)
        s0 = max(0, e - chunk)
        starts.append((s0, e))
        if e == n:
            break

    batch_sz = 4 if str(device) != "cpu" else 1
    with torch.no_grad():
        for bi in range(0, len(starts), batch_sz):
            sub = starts[bi : bi + batch_sz]
            # In xt_pad (padded by `pad` on left), original index `s0 - pad` starts at `s0`
            batch_in = torch.cat([xt_pad[:, :, s0 : s0 + full_win] for s0, _ in sub], dim=0)
            preds = model.infer_waveform(batch_in, device).cpu().numpy()
            for k_idx, (s0, e) in enumerate(sub):
                seg = preds[k_idx, :, pad : pad + (e - s0)].T.astype(np.float64)
                w = win_c[: (e - s0)].copy()
                if s0 == 0:
                    w[:ov] = 1.0
                if e == n:
                    w[-ov:] = 1.0
                out[s0:e] += seg * w
                wsum[s0:e] += w

    return out / np.maximum(wsum, 1e-12)


def _load_apollo_model(weights_path: Path, torch, nn, F):
    """Load 44.1 kHz band-split Apollo music restorer (arXiv:2409.08514; MIT loader, CC BY-SA 4.0 weights)."""
    global _CACHED_APOLLO
    if _CACHED_APOLLO is not None:
        return _CACHED_APOLLO

    class RMSNorm(nn.Module):
        def __init__(self, dim, groups=1):
            super().__init__()
            self.weight = nn.Parameter(torch.ones(dim))
            self.groups, self.eps = groups, 1e-5

        def forward(self, x):
            b, n_c, t_f = x.shape
            xf = x.reshape(b, self.groups, -1, t_f).float()
            xn = xf * torch.rsqrt(xf.pow(2).mean(-2, keepdim=True) + self.eps)
            return xn.type_as(x).reshape(b, n_c, t_f) * self.weight.reshape(1, -1, 1)

    class BandRoformer(nn.Module):
        def __init__(self, dim, num_head=8, window=100):
            super().__init__()
            self.num_head = num_head
            self.head_dim = dim // num_head
            freq = 1.0 / (10000.0 ** (torch.arange(0, self.head_dim, 2)[: (self.head_dim // 2)] / self.head_dim)).reshape(1, -1)
            pos = torch.arange(0, window).reshape(-1, 1)
            self.register_buffer("cos_freq", torch.stack([torch.cos(pos * freq)] * 2, -1).reshape(window, self.head_dim))
            self.register_buffer("sin_freq", torch.stack([torch.sin(pos * freq)] * 2, -1).reshape(window, self.head_dim))
            self.input_norm = RMSNorm(dim)
            self.input_drop = nn.Dropout(0.0)
            self.weight = nn.Conv1d(dim, dim * 3, 1, bias=False)
            self.output = nn.Conv1d(dim, dim, 1, bias=False)
            self.MLP = nn.Sequential(RMSNorm(dim), nn.Conv1d(dim, dim * 8, 1, bias=False), nn.SiLU())
            self.MLP_output = nn.Conv1d(dim * 4, dim, 1, bias=False)

        def _rope(self, t):
            seq_len, hd = t.shape[-2:]
            flat = t.reshape(-1, seq_len, hd)
            rev = t.new_tensor([-1.0, 1.0]).reshape(1, 1, 1, 2)
            neg = (torch.flip(flat.reshape(-1, seq_len, hd // 2, 2), [-1]) * rev).reshape(-1, seq_len, hd)
            return (flat * self.cos_freq[:seq_len].unsqueeze(0) + neg * self.sin_freq[:seq_len].unsqueeze(0)).reshape(t.shape)

        def forward(self, x):
            b, _, t_len = x.shape
            qkv = self.weight(self.input_norm(x)).reshape(b, self.num_head, self.head_dim * 3, t_len).mT
            q, k, v = torch.split(qkv, self.head_dim, dim=-1)
            ao = F.scaled_dot_product_attention(self._rope(q).contiguous(), self._rope(k).contiguous(), v.contiguous(), dropout_p=0.0, is_causal=False)
            out = self.output(ao.mT.reshape(b, -1, t_len)) + x
            g, z = self.MLP(out).chunk(2, dim=1)
            return out + self.MLP_output(F.silu(g) * z)

    class ConvActNorm1d(nn.Module):
        def __init__(self, c, hc, kernel=7):
            super().__init__()
            self.conv = nn.Sequential(
                nn.Conv1d(c, c, kernel, padding=(kernel - 1) // 2, groups=c),
                RMSNorm(c),
                nn.Conv1d(c, hc, 1),
                nn.SiLU(),
                nn.Conv1d(hc, c, 1),
            )

        def forward(self, x):
            return x + self.conv(x)

    class ICB(nn.Module):
        def __init__(self, c, kernel=7):
            super().__init__()
            self.blocks = nn.Sequential(ConvActNorm1d(c, c * 4, kernel), ConvActNorm1d(c, c * 4, kernel), ConvActNorm1d(c, c * 4, kernel))

        def forward(self, x):
            return self.blocks(x)

    class BSNet(nn.Module):
        def __init__(self, d):
            super().__init__()
            self.band_net = BandRoformer(d)
            self.seq_net = ICB(d)

        def forward(self, x):
            b, nb, d_c, t_f = x.shape
            bo = self.band_net(x.permute(0, 3, 2, 1).reshape(b * t_f, d_c, nb)).reshape(b, t_f, d_c, nb).permute(0, 3, 2, 1)
            return self.seq_net(bo.reshape(b * nb, d_c, t_f)).reshape(b, nb, d_c, t_f)

    class ApolloNet(nn.Module):
        def __init__(self, sr=44100, win_ms=20, feature_dim=256, num_layers=6):
            super().__init__()
            self.win = int(sr * win_ms // 1000)
            self.stride = self.win // 2
            enc_dim = self.win // 2 + 1
            self.eps = torch.finfo(torch.float32).eps
            bw = [int(self.win / 160)] * 79
            bw.append(enc_dim - sum(bw))
            self.band_width = bw
            self.BN = nn.ModuleList([nn.Sequential(RMSNorm(b * 2 + 1), nn.Conv1d(b * 2 + 1, feature_dim, 1)) for b in bw])
            self.net = nn.Sequential(*[BSNet(feature_dim) for _ in range(num_layers)])
            self.output = nn.ModuleList([nn.Sequential(RMSNorm(feature_dim), nn.Conv1d(feature_dim, b * 4, 1), nn.GLU(dim=1)) for b in bw])

        def infer_waveform(self, wav_bct, dev):
            # Keep STFT/iSTFT in real view so Metal MPS runs 100% natively without complex-tensor fallbacks
            b_sz, n_ch, n_smp = wav_bct.shape
            win_cpu = torch.hann_window(self.win)
            sp = torch.view_as_real(
                torch.stft(wav_bct.reshape(b_sz * n_ch, n_smp), n_fft=self.win, hop_length=self.stride, window=win_cpu, return_complex=True)
            ).to(dev)
            feats, idx = [], 0
            for i, bw in enumerate(self.band_width):
                sb = sp[:, idx : idx + bw]
                pwr = (sb.pow(2).sum(-1).sum(1, keepdim=True) + self.eps).sqrt()
                feats.append(self.BN[i](torch.cat([sb[..., 0] / pwr, sb[..., 1] / pwr, torch.log(pwr)], dim=1)))
                idx += bw
            f_out = self.net(torch.stack(feats, dim=1))
            t_frames = sp.shape[2]
            outs = [self.output[i](f_out[:, i]).view(b_sz * n_ch, 2, bw, t_frames).permute(0, 2, 3, 1) for i, bw in enumerate(self.band_width)]
            est_ri = torch.cat(outs, dim=1).cpu().contiguous()
            wav_out = torch.istft(torch.view_as_complex(est_ri), n_fft=self.win, hop_length=self.stride, window=win_cpu, length=n_smp)
            return wav_out.view(b_sz, n_ch, n_smp)

    if torch.cuda.is_available():
        device = torch.device("cuda")
    elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        device = torch.device("mps")
    else:
        device = torch.device("cpu")

    omegaconf_stubs = (
        "omegaconf.base.Metadata",
        "omegaconf.base.ContainerMetadata",
        "omegaconf.nodes.AnyNode",
        "omegaconf.listconfig.ListConfig",
        "omegaconf.dictconfig.DictConfig",
    )
    safe_globals = [
        torch.torch_version.TorchVersion,
        defaultdict,
        (Any, "typing.Any"),
        int,
        list,
        dict,
        *[(_IgnoredMetadata, name) for name in omegaconf_stubs],
    ]
    with torch.serialization.safe_globals(safe_globals):
        ckpt = torch.load(str(weights_path), map_location="cpu", weights_only=True)

    net = ApolloNet().eval()
    net.load_state_dict(ckpt["state_dict"], strict=True)
    net.to(device)
    _CACHED_APOLLO = (net, device)
    return _CACHED_APOLLO


def _infer_mpascnet_stereo(audio_np, torch, nn, F, np):
    """Lightweight CPU-friendly fallback restorer using MPASCNet (6.5M params, CC BY 4.0 weights)."""
    weights_path = ensure_mpascnet_weights()
    model, device = _load_mpascnet_model(weights_path, torch, nn, F)

    n = audio_np.shape[0]
    peak = float(np.max(np.abs(audio_np)) + 1e-8)
    xt = torch.from_numpy((audio_np.T / peak).astype(np.float32).copy())
    win = torch.hann_window(882)
    spec = torch.stft(xt, 882, hop_length=441, win_length=882, window=win, center=True, pad_mode="reflect", return_complex=True)
    sri = torch.view_as_real(spec)
    mag = torch.sqrt(sri[..., 0] ** 2 + sri[..., 1] ** 2 + 1e-9).pow(0.3)
    pha = torch.atan2(sri[..., 1] + 1e-10, sri[..., 0] + 1e-5)

    total_frames = mag.shape[-1]
    dm_all = torch.zeros_like(mag)
    sin_all = torch.zeros_like(pha)
    cos_all = torch.zeros_like(pha)
    wt_all = torch.zeros(2, 1, total_frames)
    chunk_f, hop_f = 400, 350
    fade_full = torch.hann_window(chunk_f)[None, None, :]

    with torch.no_grad():
        if total_frames <= chunk_f:
            dm_all, dp_all = model(mag.to(device), pha.to(device))
            dm_all, dp_all = dm_all.cpu(), dp_all.cpu()
        else:
            for s in range(0, total_frames, hop_f):
                e = min(s + chunk_f, total_frames)
                s0 = max(0, e - chunk_f)
                cm, cp = model(mag[:, :, s0:e].to(device), pha[:, :, s0:e].to(device))
                cm, cp = cm.cpu(), cp.cpu()
                dm_all[:, :, s0:e] += cm * fade_full
                sin_all[:, :, s0:e] += torch.sin(cp) * fade_full
                cos_all[:, :, s0:e] += torch.cos(cp) * fade_full
                wt_all[:, :, s0:e] += fade_full
                if e == total_frames:
                    break
            dm_all = dm_all / wt_all.clamp(min=1e-8)
            dp_all = torch.atan2(sin_all, cos_all)

    mag_lin = dm_all.pow(1.0 / 0.3)
    wav = torch.istft(
        torch.complex(mag_lin * dp_all.cos(), mag_lin * dp_all.sin()),
        882,
        hop_length=441,
        win_length=882,
        window=win,
        center=True,
        length=n,
    )
    return wav.numpy().T.astype(np.float64) * peak


def _load_mpascnet_model(weights_path: Path, torch, nn, F):
    global _CACHED_MPASCNET
    if _CACHED_MPASCNET is not None:
        return _CACHED_MPASCNET

    def attn_qkv(q, k, v, bias=None):
        scores = torch.matmul(q, k.transpose(-2, -1)) / math.sqrt(q.shape[-1])
        if bias is not None:
            scores = scores + bias
        return torch.matmul(F.softmax(scores, dim=-1), v)

    class RMSNorm(nn.Module):
        def __init__(self, dimension, groups=1):
            super().__init__()
            self.weight = nn.Parameter(torch.ones(dimension))
            self.groups, self.eps = groups, 1e-5

        def forward(self, inp):
            b, _nc = inp.shape[:2]
            inp_f = inp.reshape(b, self.groups, -1, *inp.shape[2:]).float()
            inp_n = inp_f * torch.rsqrt(inp_f.pow(2).mean(2, keepdim=True) + self.eps)
            return inp_n.type_as(inp).reshape(inp.shape) * self.weight.reshape([1, -1] + [1] * (inp.ndim - 2))

    class RotaryEmbedding(nn.Module):
        def __init__(self, dim, theta=10000.0):
            super().__init__()
            self.freqs = nn.Parameter(1.0 / (theta ** (torch.arange(0, dim, 2)[: (dim // 2)].float() / dim)))

        def rotate_queries_or_keys(self, t):
            seq = torch.arange(t.shape[-2], device=t.device, dtype=self.freqs.dtype)
            f = torch.outer(seq, self.freqs).repeat_interleave(2, dim=-1)
            tr, tp = t[..., : f.shape[-1]], t[..., f.shape[-1] :]
            xp = tr.reshape(*tr.shape[:-1], -1, 2)
            x1, x2 = xp.unbind(dim=-1)
            rh = torch.stack((-x2, x1), dim=-1).flatten(-2)
            return torch.cat((tr * f.cos().to(t.dtype) + rh * f.sin().to(t.dtype), tp), dim=-1)

    class BandBias(nn.Module):
        def __init__(self, n_fft, num_head, decoder=False):
            super().__init__()
            enc_dim = n_fft // 2 + 1
            bw = [int(n_fft / 160)] * 79
            bw.append(enc_dim - sum(bw))
            shape = (1, num_head, enc_dim, len(bw)) if decoder else (1, num_head, len(bw), enc_dim)
            self.position_bias = nn.Parameter(torch.zeros(*shape))

        def forward(self, dtype=None):
            return self.position_bias.to(dtype=dtype) if dtype is not None else self.position_bias

    class FFN4(nn.Module):
        def __init__(self, d):
            super().__init__()
            self.MLP = nn.Sequential(RMSNorm(d), nn.Conv1d(d, d * 4, 1, bias=False))
            self.MLP_output = nn.Conv1d(d * 2, d, 1, bias=False)

        def forward(self, x):
            g, z = self.MLP(x).chunk(2, dim=1)
            return x + self.MLP_output(F.silu(g) * z)

    class FFN8(nn.Module):
        def __init__(self, d):
            super().__init__()
            self.MLP = nn.Sequential(RMSNorm(d), nn.Conv1d(d, d * 8, 1, bias=False), nn.SiLU())
            self.MLP_output = nn.Conv1d(d * 4, d, 1, bias=False)

        def forward(self, x):
            g, z = self.MLP(x).chunk(2, dim=1)
            return x + self.MLP_output(F.silu(g) * z)

    class MPEncoderAttention(nn.Module):
        def __init__(self, n_fft=882, inner_dim=64, branch_dim=32, num_head=4):
            super().__init__()
            self.inner_dim, self.branch_dim, self.num_head = inner_dim, branch_dim, num_head
            self.hidden_size, self.branch_size, self.nband = inner_dim // num_head, branch_dim // num_head, 80
            self.query = nn.Parameter(torch.randn(80, inner_dim))
            self.input_norm, self.query_norm = RMSNorm(inner_dim), RMSNorm(inner_dim)
            self.query_proj = nn.Linear(inner_dim, inner_dim, bias=False)
            self.key_proj = nn.Linear(inner_dim, inner_dim, bias=False)
            self.mag_value_proj = nn.Linear(branch_dim, branch_dim, bias=False)
            self.pha_value_proj = nn.Linear(branch_dim, branch_dim, bias=False)
            self.output = nn.Linear(inner_dim, inner_dim, bias=False)
            self.band_bias, self.ffn = BandBias(n_fft, num_head, False), FFN4(inner_dim)

        def forward(self, mf, pf):
            b, l_f, _ = mf.shape
            r = self.input_norm(torch.cat((mf, pf), dim=-1).transpose(1, 2)).transpose(1, 2).contiguous()
            q = self.query_norm(self.query.unsqueeze(0).repeat(b, 1, 1).transpose(1, 2)).transpose(1, 2).contiguous()
            q_h = self.query_proj(q).reshape(b, self.nband, self.num_head, self.hidden_size).transpose(1, 2).contiguous()
            k_h = self.key_proj(r).reshape(b, l_f, self.num_head, self.hidden_size).transpose(1, 2).contiguous()
            mv = self.mag_value_proj(mf).reshape(b, l_f, self.num_head, self.branch_size).transpose(1, 2).contiguous()
            pv = self.pha_value_proj(pf).reshape(b, l_f, self.num_head, self.branch_size).transpose(1, 2).contiguous()
            o = attn_qkv(q_h, k_h, torch.cat((mv, pv), dim=-1), self.band_bias(dtype=k_h.dtype)).transpose(1, 2).reshape(b, self.nband, self.inner_dim)
            return self.ffn(self.output(o).transpose(1, 2)).transpose(1, 2).contiguous()

    class MPDecoderAttention(nn.Module):
        def __init__(self, n_fft=882, inner_dim=64, branch_dim=32, num_head=4):
            super().__init__()
            self.enc_dim, self.inner_dim, self.branch_dim, self.num_head = n_fft // 2 + 1, inner_dim, branch_dim, num_head
            self.hidden_size, self.branch_size, self.nband = inner_dim // num_head, branch_dim // num_head, 80
            self.mag_query = nn.Parameter(torch.randn(self.enc_dim, inner_dim))
            self.pha_query = nn.Parameter(torch.randn(self.enc_dim, inner_dim))
            self.input_norm, self.mag_query_norm, self.pha_query_norm = RMSNorm(inner_dim), RMSNorm(inner_dim), RMSNorm(inner_dim)
            self.mag_query_proj = nn.Linear(inner_dim, inner_dim, bias=False)
            self.pha_query_proj = nn.Linear(inner_dim, inner_dim, bias=False)
            self.key_proj = nn.Linear(inner_dim, inner_dim, bias=False)
            self.mag_value_proj = nn.Linear(inner_dim, branch_dim, bias=False)
            self.pha_value_proj = nn.Linear(inner_dim, branch_dim, bias=False)
            self.mag_output = nn.Linear(branch_dim, branch_dim, bias=False)
            self.pha_output = nn.Linear(branch_dim, branch_dim, bias=False)
            self.band_bias, self.mag_ffn, self.pha_ffn = BandBias(n_fft, num_head, True), FFN4(branch_dim), FFN4(branch_dim)

        def forward(self, inp):
            b, l_b, _ = inp.shape
            inp = self.input_norm(inp.transpose(1, 2)).transpose(1, 2).contiguous()
            mq = self.mag_query_norm(self.mag_query.unsqueeze(0).repeat(b, 1, 1).transpose(1, 2)).transpose(1, 2).contiguous()
            pq = self.pha_query_norm(self.pha_query.unsqueeze(0).repeat(b, 1, 1).transpose(1, 2)).transpose(1, 2).contiguous()
            k_h = self.key_proj(inp).reshape(b, l_b, self.num_head, self.hidden_size).transpose(1, 2).contiguous()
            mq = self.mag_query_proj(mq).reshape(b, self.enc_dim, self.num_head, self.hidden_size).transpose(1, 2).contiguous()
            pq = self.pha_query_proj(pq).reshape(b, self.enc_dim, self.num_head, self.hidden_size).transpose(1, 2).contiguous()
            mv = self.mag_value_proj(inp).reshape(b, l_b, self.num_head, self.branch_size).transpose(1, 2).contiguous()
            pv = self.pha_value_proj(inp).reshape(b, l_b, self.num_head, self.branch_size).transpose(1, 2).contiguous()
            pb = self.band_bias(dtype=k_h.dtype)
            mf = self.mag_output(attn_qkv(mq, k_h, mv, pb).transpose(1, 2).reshape(b, self.enc_dim, self.branch_dim))
            pf = self.pha_output(attn_qkv(pq, k_h, pv, pb).transpose(1, 2).reshape(b, self.enc_dim, self.branch_dim))
            return self.mag_ffn(mf.transpose(1, 2)).transpose(1, 2).contiguous(), self.pha_ffn(pf.transpose(1, 2)).transpose(1, 2).contiguous()

    class MPASCEncoder(nn.Module):
        def __init__(self):
            super().__init__()
            self.mag_input = nn.Sequential(nn.Conv2d(1, 32, 3, padding=1), RMSNorm(32))
            self.pha_input = nn.Sequential(nn.Conv2d(1, 32, 3, padding=1), RMSNorm(32))
            self.attention = MPEncoderAttention()
            self.output = nn.Sequential(nn.Conv2d(64, 128, 3, padding=1), RMSNorm(128))

        def forward(self, nm, np_):
            b, n_f, t_f = nm.shape
            mf = self.mag_input(nm.transpose(1, 2).unsqueeze(1)).permute(0, 2, 3, 1).contiguous().reshape(b * t_f, n_f, 32)
            pf = self.pha_input(np_.transpose(1, 2).unsqueeze(1)).permute(0, 2, 3, 1).contiguous().reshape(b * t_f, n_f, 32)
            f = self.attention(mf, pf).reshape(b, t_f, 80, 64).permute(0, 3, 1, 2).contiguous()
            return self.output(f).permute(0, 3, 1, 2).contiguous()

    class MPASCDecoder(nn.Module):
        def __init__(self):
            super().__init__()
            self.input = nn.Sequential(nn.ConvTranspose2d(128, 64, 3, padding=1), RMSNorm(64))
            self.attention = MPDecoderAttention()
            self.mag_output = nn.Sequential(RMSNorm(32), nn.Conv2d(32, 2, 3, padding=1), nn.GLU(dim=1))
            self.pha_output = nn.Sequential(RMSNorm(32), nn.Conv2d(32, 4, 3, padding=1), nn.GLU(dim=1))

        def forward(self, feat, nm, _np):
            b, nb, _n, t_f = feat.shape
            f = self.input(feat.permute(0, 2, 3, 1).contiguous()).permute(0, 2, 3, 1).contiguous().reshape(b * t_f, nb, 64)
            mf, pf = self.attention(f)
            mf = mf.reshape(b, t_f, 442, 32).permute(0, 3, 1, 2).contiguous()
            pf = pf.reshape(b, t_f, 442, 32).permute(0, 3, 1, 2).contiguous()
            dm = self.mag_output(mf).squeeze(1).transpose(1, 2).contiguous()
            pm = torch.clamp(nm + dm, min=1e-8)
            pv = self.pha_output(pf)
            pp = torch.atan2(pv[:, 1], pv[:, 0]).transpose(1, 2).contiguous()
            return pm, pp

    class RoformerAttention(nn.Module):
        def __init__(self, d=128, nh=8):
            super().__init__()
            self.nh, self.hs = nh, d // nh
            self.input_norm = RMSNorm(d)
            self.weight = nn.Conv1d(d, d * 3, 1, bias=False)
            self.output = nn.Conv1d(d, d, 1, bias=False)
            self.rotary_emb = RotaryEmbedding(self.hs)

        def forward(self, inp):
            b, n_c, t_f = inp.shape
            w = self.weight(self.input_norm(inp)).reshape(b, self.nh, self.hs * 3, t_f).transpose(-1, -2).contiguous()
            q_h, k_h, v_h = torch.split(w, self.hs, dim=-1)
            q_h, k_h = self.rotary_emb.rotate_queries_or_keys(q_h), self.rotary_emb.rotate_queries_or_keys(k_h)
            o = attn_qkv(q_h.contiguous(), k_h.contiguous(), v_h.contiguous()).transpose(-1, -2).contiguous().reshape(b, n_c, t_f)
            return self.output(o)

    class BiGRUFFN(nn.Module):
        def __init__(self, d=128):
            super().__init__()
            self.norm = RMSNorm(d)
            self.gru = nn.GRU(d, d * 2, batch_first=True, bidirectional=True)
            self.output = nn.Linear(d * 4, d)

        def forward(self, inp):
            o, _ = self.gru(self.norm(inp).transpose(1, 2).contiguous())
            return inp + self.output(o).transpose(1, 2).contiguous()

    class BandRoformerBlock(nn.Module):
        def __init__(self, d=128):
            super().__init__()
            self.attention, self.ffn = RoformerAttention(d), FFN8(d)

        def forward(self, inp):
            b, nb, n_c, t_f = inp.shape
            o = inp.permute(0, 3, 2, 1).contiguous().reshape(b * t_f, n_c, nb)
            return self.ffn(o + self.attention(o)).reshape(b, t_f, n_c, nb).permute(0, 3, 2, 1).contiguous()

    class TimeRoformerBlock(nn.Module):
        def __init__(self, d=128):
            super().__init__()
            self.attention, self.ffn = RoformerAttention(d), BiGRUFFN(d)

        def forward(self, inp):
            b, nb, n_c, t_f = inp.shape
            o = inp.contiguous().reshape(b * nb, n_c, t_f)
            return self.ffn(o + self.attention(o)).reshape(b, nb, n_c, t_f)

    class TSRoformerBlock(nn.Module):
        def __init__(self, d=128):
            super().__init__()
            self.band_block, self.time_block = BandRoformerBlock(d), TimeRoformerBlock(d)

        def forward(self, inp):
            return self.time_block(self.band_block(inp))

    class TSRoformer(nn.Module):
        def __init__(self):
            super().__init__()
            self.blocks = nn.ModuleList([TSRoformerBlock() for _ in range(6)])

        def forward(self, inp):
            for blk in self.blocks:
                inp = blk(inp)
            return inp

    class MPASCNet(nn.Module):
        def __init__(self):
            super().__init__()
            self.mp_asc_encoder = MPASCEncoder()
            self.tsroformer = TSRoformer()
            self.mp_asc_decoder = MPASCDecoder()

        def forward(self, nm, np_):
            return self.mp_asc_decoder(self.tsroformer(self.mp_asc_encoder(nm, np_)), nm, np_)

    device = torch.device("mps" if (hasattr(torch.backends, "mps") and torch.backends.mps.is_available()) else "cpu")
    ckpt = torch.load(str(weights_path), map_location="cpu", weights_only=True)
    net = MPASCNet().eval()
    net.load_state_dict(ckpt["generator"], strict=True)
    net.to(device)
    _CACHED_MPASCNET = (net, device)
    return _CACHED_MPASCNET
