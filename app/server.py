#!/usr/bin/env python3
import base64
import cgi
import gzip
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app.audio_analysis import (
    _decode_mono_f32,
    _tempo_window,
    analyze_audio,
    best_key,
    correlation,
    estimate_bpm,
    estimate_key,
    extract_waveform,
    goertzel,
)
from app.config import (
    ACTIVE_METADATA,
    CACHE_DIR,
    DEFAULT_OUTPUT,
    MAX_ACTIVE_JOBS,
    PROBE_TIMEOUT_SECONDS,
    STATIC,
    VERSION,
    configured_default_output,
)
from app.tooling import FFMPEG, FFPROBE, GZIP, YTDLP, run
from app.updates import _parse_version, check_for_update, version_is_newer

jobs_lock = threading.Lock()
jobs = {}
executor = ThreadPoolExecutor(max_workers=MAX_ACTIVE_JOBS)

# Used by metadata_from_info (post-download): explicit lossy membership test.
# After ffprobe identifies the codec on disk, anything in this set triggers a
# lossy-source warning. Keep this list narrow.
LOSSY_CODECS = frozenset({"mp3", "aac", "opus", "vorbis", "m4a"})

# Used by _is_lossy_for_probe (pre-download): defensive — codecs NOT in this
# set are classified lossy. Includes uncommon-but-known lossless formats so
# that a flac/alac/wav probe never accidentally flips the dropdown to MP3 320.
# Do not assume LOSSY_CODECS and LOSSLESS_CODECS are complementary; they cover
# different call sites and different sets of codec names.
LOSSLESS_CODECS = frozenset({
    "flac", "alac", "wav",
    "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be", "pcm_f32le",
    "ape", "tta", "wv",
})


def _is_lossy_for_probe(codec):
    """Defensive lossy classifier for pre-download probes.

    Known lossless → False. Known lossy or unknown or missing → True (defensive,
    so we never silently upcode an unknown source to AIFF).
    """
    if not codec:
        return True
    return codec not in LOSSLESS_CODECS


SUFFIX_ALIASES = {
    "wave": "wav",
    "aif": "aiff",
    "aifc": "aiff",
}


def normalize_suffix(suffix):
    """Lowercase a file suffix and collapse common aliases (wave→wav, aif→aiff)."""
    if not suffix:
        return ""
    return SUFFIX_ALIASES.get(suffix.lower(), suffix.lower())


def can_passthrough(source_path, output_format):
    """True when the source file is already in the requested output format
    and can be remuxed bit-exact instead of re-encoded.

    Compares normalized file extensions only — codec-vs-container quirks fall
    back to convert_audio, which is the safe path.
    """
    if not output_format:
        return False
    suffix = Path(source_path).suffix.lstrip(".")
    return normalize_suffix(suffix) == output_format.lower()


def build_probe_response(info):
    """Convert a yt-dlp -j info dict into a probe API response."""
    raw_codec = info.get("acodec") or info.get("codec")
    if isinstance(raw_codec, str) and raw_codec.lower() == "none":
        raw_codec = info.get("codec")
        if isinstance(raw_codec, str) and raw_codec.lower() == "none":
            raw_codec = None
    codec = raw_codec.lower() if isinstance(raw_codec, str) and raw_codec else None

    raw_bitrate = info.get("abr")
    if raw_bitrate is None:
        raw_bitrate = info.get("tbr")
    bitrate = int(round(float(raw_bitrate) * 1000)) if raw_bitrate is not None else None

    artist = info.get("artist") or info.get("creator") or info.get("uploader")

    thumbnail = info.get("thumbnail")
    if not thumbnail:
        candidates = info.get("thumbnails") or []
        if candidates:
            best = max(candidates, key=lambda item: item.get("width") or 0)
            thumbnail = best.get("url")

    duration = info.get("duration")
    if duration is not None:
        try:
            duration = float(duration)
        except (TypeError, ValueError):
            duration = None

    return {
        "title": info.get("title"),
        "artist": artist,
        "duration": duration,
        "codec": codec,
        "bitrate": bitrate,
        "thumbnail": thumbnail,
        "ext": info.get("ext"),
        "lossy": _is_lossy_for_probe(codec),
    }


def friendly_source_error(stderr, url):
    """Translate raw yt-dlp stderr into a short message fit for the UI.

    The case that prompted this: SoundCloud serves monetized / Go+ tracks as
    DRM-only or sign-in-gated to anonymous clients. Their plain MP3 transcodings
    404 (401 unauthenticated) and the only streams that resolve are FairPlay /
    Widevine DRM, which can't be decrypted without an account — so there is no
    anonymous way to fetch the audio. yt-dlp simply dies on the 404 ("Unable to
    download JSON metadata"), which otherwise reaches the user as silence. Name
    the real reason instead, while letting ordinary failures pass through.
    """
    text = (stderr or "").strip()
    low = text.lower()
    host = (urlparse(url).netloc or "").lower()
    is_soundcloud = "soundcloud" in host or "soundcloud" in low

    # Precise signal for the DRM / login-gated case (the per-format fetch failing),
    # distinct from a plain resolve 404 on a deleted/private track ("webpage").
    sc_gated = is_soundcloud and (
        "drm" in low
        or "http error 401" in low
        or "json metadata" in low
        or "format info" in low
        or "requested format is not available" in low
    )
    if sc_gated:
        return (
            "SoundCloud is serving this track as DRM-protected / sign-in-only "
            "(a monetized or Go+ track), so it can't be downloaded anonymously. "
            "Tracks that offer free streaming or a download still work."
        )
    if "drm" in low:
        return "This track is DRM-protected, so it can't be downloaded."
    if "http error 403" in low or "private" in low or "forbidden" in low:
        return "This track looks private or restricted at the source."
    if "unsupported url" in low or "is not a valid url" in low:
        return "That doesn't look like a link this app can read."
    if "http error 404" in low or "not found" in low or "unable to extract" in low:
        return "Couldn't read this link — the track may be private, region-locked, or removed."
    if "timed out" in low or "timeout" in low:
        return "The source timed out. Check your connection and try again."
    return text.splitlines()[-1] if text else "Couldn't read this link."


def probe_url(url):
    """Run `yt-dlp -j` against URL and return a probe response dict.

    Raises RuntimeError with a UI-friendly error message on any failure.
    """
    try:
        result = subprocess.run(
            [YTDLP, "-j", "--no-playlist", "--ignore-config", "--skip-download", url],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Probe timed out after {PROBE_TIMEOUT_SECONDS} seconds")
    if result.returncode != 0:
        raise RuntimeError(friendly_source_error(result.stderr, url))
    info = json.loads(result.stdout)
    return build_probe_response(info)


def ytdlp_ffmpeg_args():
    """Tell yt-dlp where ffmpeg lives when app launchers provide a minimal PATH."""
    return ["--ffmpeg-location", str(Path(FFMPEG).parent)]


def run_ytdlp(cmd, url):
    """Run a yt-dlp command, mapping failures to a UI-friendly reason.

    Same translation the probe uses, so a download that hits a DRM / gated
    SoundCloud track explains itself in the crate instead of dumping a traceback.
    """
    result = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise RuntimeError(friendly_source_error(result.stderr, url))
    return result


def update_job(job_id, **changes):
    with jobs_lock:
        jobs[job_id].update(changes)
        jobs[job_id]["updated_at"] = time.time()


def public_jobs():
    with jobs_lock:
        return sorted(jobs.values(), key=lambda item: item["created_at"], reverse=True)


def sanitize(value, fallback="Unknown"):
    value = re.sub(r'[\/\\?%*|"<>:]', "", value or "")
    value = re.sub(r"\s+", " ", value).strip()
    return value or fallback


def unique_path(folder, stem, suffix):
    candidate = folder / f"{stem}.{suffix}"
    index = 2
    while candidate.exists():
        candidate = folder / f"{stem} {index}.{suffix}"
        index += 1
    return candidate


def parse_title_artist(name):
    for sep in (" - ", " – ", " — "):
        if sep in name:
            left, right = name.split(sep, 1)
            return left.strip(), right.strip()
    return name.strip(), None


def ffprobe(path):
    result = run([
        FFPROBE,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ])
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
    fmt = data.get("format", {})
    return {
        "duration": float(fmt["duration"]) if fmt.get("duration") else None,
        "codec": audio.get("codec_name"),
        "bitrate": int(audio.get("bit_rate") or fmt.get("bit_rate") or 0) or None,
        "channel_layout": audio.get("channel_layout"),
        "sample_rate": int(audio.get("sample_rate") or 0) or None,
    }


def metadata_from_info(info_path, audio_path, source_url=None):
    info = {}
    if info_path and Path(info_path).exists():
        info = json.loads(Path(info_path).read_text())

    probe = ffprobe(audio_path)
    filename_title, filename_artist = parse_title_artist(Path(audio_path).stem)
    codec = (probe.get("codec") or "").lower()

    artist = info.get("artist") or info.get("creator") or info.get("uploader") or filename_artist
    return {
        "title": info.get("title") or filename_title,
        "artist": artist,
        "album": info.get("album"),
        "genre": info.get("genre"),
        "mood": info.get("mood"),
        "uploader": info.get("uploader"),
        "upload_date": info.get("upload_date"),
        "source_url": info.get("webpage_url") or info.get("original_url") or source_url,
        "platform": info.get("extractor_key") or (urlparse(source_url).netloc if source_url else "Local"),
        "duration": probe.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "source_codec": probe.get("codec"),
        "source_bitrate": probe.get("bitrate"),
        "channel_layout": probe.get("channel_layout"),
        "sample_rate": probe.get("sample_rate"),
        "is_lossy": codec in LOSSY_CODECS,
    }


def warnings_for(metadata, output_format):
    warnings = []
    if metadata.get("duration") and metadata["duration"] > 20 * 60:
        warnings.append("Track is over 20 minutes")
    if metadata.get("is_lossy") and output_format in {"wav", "aiff"}:
        warnings.append(f"{output_format.upper()} output is converted from a lossy source")
    if "mono" in (metadata.get("channel_layout") or "").lower():
        warnings.append("Source appears mono")
    if not metadata.get("title") or not metadata.get("artist"):
        warnings.append("Metadata is incomplete")
    bitrate = metadata.get("source_bitrate")
    if metadata.get("is_lossy") and bitrate and bitrate < 192000:
        warnings.append("Lossy source bitrate appears low")
    return warnings


def download_source(url, workdir):
    output_template = str(workdir / "source.%(ext)s")
    run_ytdlp([
        YTDLP,
        "--no-playlist",
        "--ignore-config",
        *ytdlp_ffmpeg_args(),
        "-f", "ba/best",
        "--write-info-json",
        "--write-thumbnail",
        "--convert-thumbnails", "jpg",
        "-o", output_template,
        url,
    ], url)
    audio_extensions_excluded = {"json", "jpg", "jpeg", "png", "webp", "part"}
    audio_candidates = [
        path for path in workdir.iterdir()
        if path.suffix.lower().lstrip(".") not in audio_extensions_excluded
    ]
    if not audio_candidates:
        raise RuntimeError("No downloadable audio file was produced.")
    info_path = next((path for path in workdir.iterdir() if path.name.endswith(".info.json")), None)
    thumbnail_extensions = {".jpg", ".jpeg", ".png"}
    thumbnail_path = next(
        (path for path in workdir.iterdir() if path.suffix.lower() in thumbnail_extensions),
        None,
    )
    return audio_candidates[0], info_path, thumbnail_path


def convert_audio(source_path, metadata, output_dir, output_format, thumbnail_path=None):
    artist = sanitize(metadata.get("artist") or metadata.get("uploader"), "Unknown Artist")
    title = sanitize(metadata.get("title") or Path(source_path).stem, "Unknown Title")
    output_folder = Path(output_dir).expanduser()
    output_folder.mkdir(parents=True, exist_ok=True)
    output_path = unique_path(output_folder, sanitize(f"{title} - {artist}"), output_format)

    has_cover = thumbnail_path is not None and Path(thumbnail_path).exists() and output_format != "wav"

    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source_path)]
    if has_cover:
        args += ["-i", str(thumbnail_path)]

    if has_cover:
        args += ["-map", "0:a", "-map", "1:v"]
    else:
        args += ["-vn"]

    args += [
        "-map_metadata", "0",
        "-ar", "44100",
        "-ac", "2",
        "-metadata", f"title={title}",
        "-metadata", f"artist={artist}",
    ]

    if output_format == "wav":
        args += ["-sample_fmt", "s16", "-c:a", "pcm_s16le"]
    elif output_format == "aiff":
        args += ["-sample_fmt", "s16", "-c:a", "pcm_s16be"]
        if has_cover:
            args += ["-c:v", "mjpeg", "-write_id3v2", "1"]
        args += ["-f", "aiff"]
    else:  # mp3
        args += ["-c:a", "libmp3lame", "-b:a", "320k"]
        if has_cover:
            args += [
                "-c:v", "mjpeg",
                "-id3v2_version", "3",
                "-metadata:s:v", "title=Album cover",
                "-metadata:s:v", "comment=Cover (front)",
            ]

    args.append(str(output_path))
    run(args)
    return output_path


_ATTACHED_PIC_CONTAINERS = frozenset({".mp3", ".m4a", ".mp4", ".ogg", ".opus", ".flac"})

# Ogg/Opus containers use METADATA_BLOCK_PICTURE (Vorbis comment) rather than a muxed
# video stream. These containers reject -map 1:v with any codec ffmpeg supports.
_VORBIS_COMMENT_CONTAINERS = frozenset({".ogg", ".opus"})


def _metadata_block_picture_b64(thumbnail_path):
    """Return a base64-encoded FLAC/Vorbis METADATA_BLOCK_PICTURE blob for the given image."""
    img_data = Path(thumbnail_path).read_bytes()
    suffix = Path(thumbnail_path).suffix.lower()
    mime = b"image/jpeg" if suffix in {".jpg", ".jpeg"} else b"image/png"
    desc = b""
    pic_type = 3  # Cover (front)
    width = height = depth = colors = 0
    bloc = struct.pack(">I", pic_type)
    bloc += struct.pack(">I", len(mime)) + mime
    bloc += struct.pack(">I", len(desc)) + desc
    bloc += struct.pack(">IIII", width, height, depth, colors)
    bloc += struct.pack(">I", len(img_data)) + img_data
    return base64.b64encode(bloc).decode()


def copy_original(source_path, metadata, output_dir, thumbnail_path=None, suffix_override=None):
    artist = sanitize(metadata.get("artist") or metadata.get("uploader"), "Unknown Artist")
    title = sanitize(metadata.get("title") or Path(source_path).stem, "Unknown Title")
    output_folder = Path(output_dir).expanduser()
    output_folder.mkdir(parents=True, exist_ok=True)
    raw_suffix = suffix_override or Path(source_path).suffix.lstrip(".") or "audio"
    suffix = normalize_suffix(raw_suffix) or raw_suffix.lower()
    output_path = unique_path(output_folder, sanitize(f"{title} - {artist}"), suffix)

    container = Path(source_path).suffix.lower()
    has_cover = (
        thumbnail_path is not None
        and Path(thumbnail_path).exists()
        and container in _ATTACHED_PIC_CONTAINERS
    )

    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source_path)]

    if has_cover and container not in _VORBIS_COMMENT_CONTAINERS:
        args += ["-i", str(thumbnail_path)]
        args += ["-map", "0:a", "-map", "1:v"]
        args += ["-c:a", "copy", "-c:v", "mjpeg"]
        args += ["-disposition:v:0", "attached_pic"]
    else:
        args += ["-vn", "-c:a", "copy"]

    args += [
        "-map_metadata", "0",
        "-metadata", f"title={title}",
        "-metadata", f"artist={artist}",
    ]

    if has_cover and container in _VORBIS_COMMENT_CONTAINERS:
        args += ["-metadata", f"METADATA_BLOCK_PICTURE={_metadata_block_picture_b64(thumbnail_path)}"]

    args.append(str(output_path))
    run(args)
    return output_path


def append_metadata(report):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with ACTIVE_METADATA.open("a") as handle:
        handle.write(json.dumps(report, sort_keys=True) + "\n")
    with ACTIVE_METADATA.open() as handle:
        lines = sum(1 for _ in handle)
    if lines >= 50:
        archive = CACHE_DIR / f"metadata-{int(time.time())}.jsonl"
        ACTIVE_METADATA.rename(archive)
        with archive.open("rb") as source, gzip.open(f"{archive}.gz", "wb") as dest:
            shutil.copyfileobj(source, dest)
        archive.unlink(missing_ok=True)


def process_job(job_id):
    with jobs_lock:
        job = jobs[job_id]
        input_kind = job["input_kind"]
        input_value = job["input_value"]
        output_format = job["format"]
        output_dir = Path(job["output_dir"]).expanduser()

    workdir = Path(tempfile.mkdtemp(prefix=f"formydj-{job_id}-"))
    try:
        update_job(job_id, status="downloading", progress="Preparing source")
        if input_kind == "url":
            source_path, info_path, thumbnail_path = download_source(input_value, workdir)
            source_url = input_value
        else:
            source_path = Path(input_value)
            info_path = None
            thumbnail_path = None
            source_url = None

        update_job(job_id, status="analyzing", progress="Reading metadata")
        metadata = metadata_from_info(info_path, source_path, source_url)
        update_job(
            job_id,
            title=metadata.get("title"),
            artist=metadata.get("artist") or metadata.get("uploader"),
            genre=metadata.get("genre"),
            duration_seconds=metadata.get("duration"),
            cover_url=metadata.get("thumbnail"),
            warnings=warnings_for(metadata, output_format),
        )

        key = None
        try:
            key = estimate_key(source_path, workdir)
        except Exception as exc:
            update_job(job_id, warnings=jobs[job_id].get("warnings", []) + [f"Key estimate failed: {exc}"])
        update_job(job_id, estimated_key=key)  # surface key as soon as it's known

        bpm = None
        waveform = []
        try:
            bpm, waveform = analyze_audio(source_path, workdir)
        except Exception as exc:
            update_job(job_id, warnings=jobs[job_id].get("warnings", []) + [f"Audio analysis failed: {exc}"])
        update_job(job_id, estimated_bpm=bpm, waveform=waveform)  # surface BPM + waveform live

        update_job(job_id, status="converting", progress=f"Writing {output_format.upper()}")
        if output_format == "original":
            output_path = copy_original(source_path, metadata, output_dir, thumbnail_path=thumbnail_path)
        elif can_passthrough(source_path, output_format):
            output_path = copy_original(
                source_path,
                metadata,
                output_dir,
                thumbnail_path=thumbnail_path,
                suffix_override=output_format,
            )
        else:
            output_path = convert_audio(source_path, metadata, output_dir, output_format, thumbnail_path=thumbnail_path)
        report = {
            "id": job_id,
            "created_at": job["created_at"],
            "input_kind": input_kind,
            "input_value": input_value,
            "output_path": str(output_path),
            "output_format": output_format,
            "metadata": metadata,
            "estimated_key": key,
            "estimated_bpm": bpm,
            "waveform": waveform,
            "warnings": jobs[job_id].get("warnings", []),
        }
        append_metadata(report)
        update_job(job_id, status="finished", progress="Done", output_path=str(output_path), report=report)
    except Exception as exc:
        update_job(job_id, status="failed", progress="Failed", error=str(exc))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def enqueue(input_kind, input_value, output_format, output_dir):
    job_id = uuid.uuid4().hex
    with jobs_lock:
        jobs[job_id] = {
            "id": job_id,
            "created_at": time.time(),
            "created_at_display": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "updated_at": time.time(),
            "input_kind": input_kind,
            "input_value": input_value,
            "format": output_format,
            "output_dir": output_dir,
            "status": "queued",
            "progress": "Waiting",
            "warnings": [],
        }
    executor.submit(process_job, job_id)
    return jobs[job_id]


def choose_output_folder(current_path):
    configured_output = configured_default_output()
    if configured_output:
        return str(configured_output)

    default_path = Path(current_path or DEFAULT_OUTPUT).expanduser()
    if not default_path.exists():
        default_path = default_path.parent if default_path.parent.exists() else Path.home()

    script = """
on run argv
  set defaultPath to POSIX file (item 1 of argv)
  set selectedFolder to choose folder with prompt "Choose ForMyDJ output folder" default location defaultPath
  return POSIX path of selectedFolder
end run
"""
    result = subprocess.run(
        ["osascript", "-e", script, str(default_path)],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        if "User canceled" in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip() or "Could not open folder picker")
    return result.stdout.strip().rstrip("/") or None


class Handler(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        parsed = urlparse(path)
        if parsed.path == "/":
            return str(STATIC / "index.html")
        return str(STATIC / parsed.path.lstrip("/"))

    def end_headers(self):
        # This is a localhost desktop wrapper — there is no benefit to caching,
        # and a stale WebView cache means an app update shows the old UI. Force
        # every response fresh so updates always take effect immediately.
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def send_head(self):
        # Defeat conditional-request 304s: strip the request validators so
        # SimpleHTTPRequestHandler can never answer "Not Modified" from cache.
        for header in ("If-Modified-Since", "If-None-Match"):
            if header in self.headers:
                del self.headers[header]
        return super().send_head()

    def send_json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/jobs":
            default_output = configured_default_output()
            self.send_json({
                "jobs": public_jobs(),
                "default_output": str(default_output) if default_output else None,
            })
            return
        if parsed.path == "/api/version":
            force = parse_qs(parsed.query).get("refresh") == ["1"]
            self.send_json(check_for_update(force=force))
            return
        if parsed.path == "/api/probe":
            params = parse_qs(parsed.query)
            url = (params.get("url") or [""])[0].strip()
            if not url:
                self.send_json({"error": "Missing url"}, 400)
                return
            try:
                self.send_json(probe_url(url))
            except Exception as exc:
                self.send_json({"error": str(exc)}, 502)
            return
        return super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/jobs":
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            link = (payload.get("link") or "").strip()
            output_format = (payload.get("format") or "aiff").lower()
            output_dir = (payload.get("output_dir") or "").strip()
            if not link:
                self.send_json({"error": "Missing link"}, 400)
                return
            if not output_dir:
                self.send_json({"error": "Choose an output folder before downloading."}, 400)
                return
            self.send_json({"job": enqueue("url", link, output_format, output_dir)})
            return

        if parsed.path == "/api/upload":
            form = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ={
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": self.headers.get("Content-Type"),
            })
            output_format = (form.getfirst("format") or "aiff").lower()
            output_dir = (form.getfirst("output_dir") or "").strip()
            file_item = form["file"] if "file" in form else None
            if file_item is None or not file_item.filename:
                self.send_json({"error": "Missing file"}, 400)
                return
            if not output_dir:
                self.send_json({"error": "Choose an output folder before converting."}, 400)
                return
            upload_dir = CACHE_DIR / "uploads" / uuid.uuid4().hex
            upload_dir.mkdir(parents=True, exist_ok=True)
            upload_path = upload_dir / sanitize(file_item.filename)
            with upload_path.open("wb") as handle:
                shutil.copyfileobj(file_item.file, handle)
            self.send_json({"job": enqueue("file", str(upload_path), output_format, output_dir)})
            return

        if parsed.path == "/api/cache/clear":
            shutil.rmtree(CACHE_DIR, ignore_errors=True)
            self.send_json({"ok": True})
            return

        if parsed.path == "/api/output/choose":
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            try:
                path = choose_output_folder(payload.get("current_path") or str(Path.home() / "Downloads"))
            except Exception as exc:
                self.send_json({"error": str(exc)}, 500)
                return
            self.send_json({"path": path, "cancelled": path is None})
            return

        self.send_json({"error": "Not found"}, 404)


def main():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("FORMYDJ_PORT", "8765"))
    host = os.environ.get("FORMYDJ_HOST", "127.0.0.1")
    server = ThreadingHTTPServer((host, port), Handler)
    display_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{display_host}:{port}"
    print(f"ForMyDJ running at {url}")
    if os.environ.get("FORMYDJ_NO_BROWSER") != "1":
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
