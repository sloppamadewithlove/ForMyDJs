"""Tests for Audio-DLSS lossy-to-24-bit WAV & AIFF restoration, edge cases, and CDJ headers."""

import hashlib
import json
import struct
import subprocess
from pathlib import Path

import pytest

from app import cli, http_api, jobs as job_service
from app.media import metadata_from_info
from app.restoration import (
    _ensure_verified_weights,
    restore_to_pcm24,
    restore_to_wav24,
    write_form_pcm24_aiff,
    write_riff_pcm24_wav,
)
from app.tooling import FFMPEG, FFPROBE


ROGER_MARTINEZ_TEST_URL = (
    "https://soundcloud.com/higherstatesmusic/"
    "roger-martinez-wanna-be-with-you-roger-martinez-healing-darkness-remix-1"
)


def _make_test_mp3(
    path: Path,
    *,
    duration_s: float = 2.5,
    sample_rate: int = 44100,
    lowpass_hz: int = None,
    gain_db: float = 0.0,
    bitrate: str = "320k",
) -> Path:
    """Synthesize a test MP3 with optional low-pass, sample rate, or hot >0 dBFS gain."""
    af_parts = []
    if lowpass_hz:
        af_parts.append(
            f"lowpass=f={lowpass_hz}:poles=2,lowpass=f={lowpass_hz}:poles=2,lowpass=f={lowpass_hz}:poles=2"
        )
    if gain_db != 0.0:
        af_parts.append(f"volume={gain_db}dB")
    cmd = [
        FFMPEG,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"anoisesrc=color=pink:r={sample_rate}:d={duration_s}:a=0.35",
        "-ac",
        "2",
    ]
    if af_parts:
        cmd += ["-af", ",".join(af_parts)]
    cmd += ["-c:a", "libmp3lame", "-b:a", bitrate, str(path)]
    subprocess.run(cmd, check=True)
    return path


def _make_cover_jpg(path: Path) -> Path:
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=blue:size=96x96:d=0.04",
            "-frames:v",
            "1",
            str(path),
        ],
        check=True,
    )
    return path


class TestRiffPcm24AndFormAiffHeaders:
    def test_writes_0x0001_wave_format_pcm_not_0xfffe(self, tmp_path):
        wav_path = tmp_path / "cdj_safe.wav"
        pcm_bytes = b"\x00\x10\x20\x00\xf0\xdf" * 100
        write_riff_pcm24_wav(wav_path, pcm_bytes, 44100, "Track Title", "DJ Artist")

        raw = wav_path.read_bytes()
        assert raw[:4] == b"RIFF"
        assert raw[8:12] == b"WAVE"
        assert raw[12:16] == b"fmt "

        fmt_size = struct.unpack("<I", raw[16:20])[0]
        format_tag, channels, sample_rate, byte_rate, block_align, bits = struct.unpack("<HHIIHH", raw[20:36])
        assert fmt_size == 16
        assert format_tag == 0x0001, "Pioneer CDJs reject 0xFFFE WAVE_FORMAT_EXTENSIBLE with E-8305"
        assert channels == 2
        assert sample_rate == 44100
        assert bits == 24
        assert block_align == 6
        assert byte_rate == 44100 * 6

    def test_ffprobe_reads_24bit_pcm_s24le_and_info_tags(self, tmp_path):
        wav_path = tmp_path / "tagged.wav"
        pcm_bytes = b"\x00\x00\x00\x00\x00\x00" * 441
        write_riff_pcm24_wav(wav_path, pcm_bytes, 44100, "Something Else", "Archie Hamilton")

        res = subprocess.run(
            [FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(wav_path)],
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        )
        assert '"pcm_s24le"' in res.stdout
        assert '"bits_per_sample": 24' in res.stdout
        assert "Something Else" in res.stdout
        assert "Archie Hamilton" in res.stdout

    def test_writes_canonical_form_aiff_24bit_with_cover_and_id3(self, tmp_path):
        aiff_path = tmp_path / "roger_martinez.aiff"
        cover_path = _make_cover_jpg(tmp_path / "cover.jpg")
        pcm_be = b"\x20\x10\x00\xdf\xf0\x00" * 441
        write_form_pcm24_aiff(
            aiff_path,
            pcm_be,
            44100,
            "Wanna Be With You (Healing Darkness Remix)",
            "Roger Martinez",
            genre="Future Progressive",
            thumbnail_path=cover_path,
        )

        raw = aiff_path.read_bytes()
        assert raw[:4] == b"FORM"
        assert raw[8:12] == b"AIFF", "Must write uncompressed FORM/AIFF, never AIFC"

        probe = json.loads(
            subprocess.run(
                [FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(aiff_path)],
                check=True,
                text=True,
                stdout=subprocess.PIPE,
            ).stdout
        )
        audio_streams = [s for s in probe["streams"] if s["codec_type"] == "audio"]
        video_streams = [s for s in probe["streams"] if s["codec_type"] == "video"]
        assert len(audio_streams) == 1
        assert audio_streams[0]["codec_name"] == "pcm_s24be"
        assert audio_streams[0]["bits_per_sample"] == 24
        assert audio_streams[0]["sample_rate"] == "44100"
        assert audio_streams[0]["channels"] == 2
        assert len(video_streams) == 1
        assert video_streams[0]["codec_name"] == "mjpeg"
        tags = probe["format"].get("tags", {})
        assert tags.get("title") == "Wanna Be With You (Healing Darkness Remix)"
        assert tags.get("artist") == "Roger Martinez"


class TestWeightIntegrityPinning:
    def test_rejects_tampered_sha256_checkpoint(self, tmp_path):
        fake_url_file = tmp_path / "remote.bin"
        fake_url_file.write_bytes(b"corrupted-checkpoint-payload")
        target = tmp_path / "model.bin"

        with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
            _ensure_verified_weights(
                target,
                fake_url_file.as_uri(),
                expected_sha256="0" * 64,
                max_bytes=1024 * 1024,
            )
        assert not target.exists()

    def test_accepts_exact_matching_sha256_checkpoint(self, tmp_path):
        payload = b"verified-model-bytes-12345"
        expected = hashlib.sha256(payload).hexdigest()
        remote = tmp_path / "remote_ok.bin"
        remote.write_bytes(payload)
        target = tmp_path / "cached_ok.bin"

        out = _ensure_verified_weights(target, remote.as_uri(), expected_sha256=expected, max_bytes=1024)
        assert out == target
        assert target.read_bytes() == payload


class TestRestorationPipelineAndEdgeCases:
    def test_mp3_to_wav_and_mp3_to_aiff_are_bit_identical_24bit_pcm(self, tmp_path):
        mp3_path = _make_test_mp3(tmp_path / "roger_test.mp3", lowpass_hz=15500, gain_db=4.0, bitrate="128k")
        cover_path = _make_cover_jpg(tmp_path / "thumb.jpg")
        meta = {
            "title": "Wanna Be With You",
            "artist": "Roger Martinez",
            "genre": "Future Progressive",
            "source_url": ROGER_MARTINEZ_TEST_URL,
            "is_lossy": True,
            "source_codec": "mp3",
            "source_bitrate": 128000,
        }
        wav_path, wav_stats = restore_to_pcm24(
            mp3_path, meta, tmp_path / "wav_out", tmp_path, output_format="wav", allow_neural=False
        )
        aiff_path, aiff_stats = restore_to_pcm24(
            mp3_path,
            meta,
            tmp_path / "aiff_out",
            tmp_path,
            output_format="aiff",
            thumbnail_path=cover_path,
            allow_neural=False,
        )

        assert wav_path.suffix == ".wav"
        assert aiff_path.suffix == ".aiff"
        assert wav_stats["riff_format_tag"] == "0x0001"
        assert aiff_stats["riff_format_tag"] == "FORM/AIFF"
        assert wav_stats["pcm_codec"] == "pcm_s24le"
        assert aiff_stats["pcm_codec"] == "pcm_s24be"
        assert wav_stats["final_true_peak_dbtp"] <= -0.3
        assert aiff_stats["final_true_peak_dbtp"] == wav_stats["final_true_peak_dbtp"]

        # Decode both 24-bit files to raw s32le and verify zero PCM difference across every sample!
        w_pcm = subprocess.run(
            [FFMPEG, "-v", "error", "-i", str(wav_path), "-f", "s32le", "-c:a", "pcm_s32le", "-"],
            check=True,
            stdout=subprocess.PIPE,
        ).stdout
        a_pcm = subprocess.run(
            [FFMPEG, "-v", "error", "-i", str(aiff_path), "-f", "s32le", "-c:a", "pcm_s32le", "-"],
            check=True,
            stdout=subprocess.PIPE,
        ).stdout
        assert w_pcm == a_pcm, "24-bit WAV and 24-bit AIFF decoded PCM streams must be 100% bit-identical"

    def test_hot_320k_mp3_rescues_headroom_and_bypasses_ai(self, tmp_path):
        mp3_path = _make_test_mp3(tmp_path / "hot320.mp3", gain_db=9.0, bitrate="320k")
        out_dir = tmp_path / "out"
        wav_path, stats = restore_to_wav24(
            mp3_path,
            {"title": "Hot Mix", "artist": "Test DJ", "is_lossy": True, "source_codec": "mp3", "source_bitrate": 320000},
            out_dir,
            tmp_path,
            allow_neural=False,
        )
        assert wav_path.exists()
        assert stats["riff_format_tag"] == "0x0001"
        assert stats["final_true_peak_dbtp"] <= -0.3
        assert stats["route_class"] in {"class_b_bypass_ai", "class_c_natural_rolloff_bypass_ai"}
        assert struct.unpack("<H", wav_path.read_bytes()[20:22])[0] == 0x0001

        wav_m1, stats_m1 = restore_to_wav24(
            mp3_path,
            {"title": "Hot Mix", "artist": "Test DJ", "is_lossy": True, "source_codec": "mp3", "source_bitrate": 320000},
            tmp_path / "out_m1",
            tmp_path,
            allow_neural=False,
            ceiling_dbtp=-1.0,
        )
        assert wav_m1.exists()
        assert stats_m1["final_true_peak_dbtp"] <= -1.0

    def test_brickwalled_14khz_mp3_detects_class_a_cutoff(self, tmp_path):
        mp3_path = _make_test_mp3(tmp_path / "transcode128.mp3", lowpass_hz=14000, bitrate="128k")
        out_dir = tmp_path / "out"
        wav_path, stats = restore_to_wav24(
            mp3_path,
            {"title": "Old Rip", "artist": "Unknown Artist", "is_lossy": True, "source_codec": "mp3", "source_bitrate": 128000},
            out_dir,
            tmp_path,
            allow_neural=False,
        )
        assert wav_path.exists()
        assert stats["route_class"] == "class_a_full_ai_bwe"
        assert 12000.0 <= stats["cutoff_hz"] <= 16500.0
        assert stats["final_true_peak_dbtp"] <= -0.3

    def test_low_samplerate_22khz_mp3_routes_to_class_a_nyquist(self, tmp_path):
        mp3_path = _make_test_mp3(tmp_path / "old22k.mp3", sample_rate=22050, bitrate="64k")
        out_dir = tmp_path / "out22"
        wav_path, stats = restore_to_wav24(
            mp3_path,
            {"title": "Old 22k", "artist": "Crate", "is_lossy": True, "sample_rate": 22050},
            out_dir,
            tmp_path,
            allow_neural=False,
        )
        assert wav_path.exists()
        assert stats["route_class"] == "class_a_full_ai_bwe"
        assert stats["cutoff_hz"] <= 11500.0

    def test_ultrashort_30ms_oneshot_does_not_crash_in_wav_or_aiff(self, tmp_path):
        mp3_path = _make_test_mp3(tmp_path / "oneshot.mp3", duration_s=0.03, bitrate="128k")
        for fmt, expected_tag in (("wav", "0x0001"), ("aiff", "FORM/AIFF")):
            out_path, stats = restore_to_pcm24(
                mp3_path,
                {"title": "Hat Tick", "artist": "DJ", "is_lossy": True},
                tmp_path / f"out_{fmt}",
                tmp_path,
                output_format=fmt,
                allow_neural=False,
            )
            assert out_path.exists()
            assert stats["riff_format_tag"] == expected_tag

    def test_truncated_decode_raises_runtime_error(self, tmp_path):
        mp3_path = _make_test_mp3(tmp_path / "short.mp3", duration_s=0.5, bitrate="128k")
        with pytest.raises(RuntimeError, match="truncated"):
            restore_to_wav24(
                mp3_path,
                {"title": "Broken", "artist": "DJ", "is_lossy": True, "duration": 120.0},
                tmp_path / "out_err",
                tmp_path,
                allow_neural=False,
            )

    def test_cli_mp3_to_wav_and_mp3_to_aiff_commands(self, tmp_path):
        with job_service.jobs_lock:
            job_service.jobs.clear()
        mp3_path = _make_test_mp3(tmp_path / "input.mp3", gain_db=3.0, bitrate="320k")

        wav_dir = tmp_path / "cli_wav"
        rc_wav = cli.main(["file", str(mp3_path), "--format", "wav", "--output", str(wav_dir), "--json"])
        assert rc_wav == 0
        wavs = list(wav_dir.glob("*.wav"))
        assert len(wavs) == 1
        assert struct.unpack("<H", wavs[0].read_bytes()[20:22])[0] == 0x0001

        aiff_dir = tmp_path / "cli_aiff"
        rc_aiff = cli.main(["file", str(mp3_path), "--format", "aiff", "--output", str(aiff_dir), "--json"])
        assert rc_aiff == 0
        aiffs = list(aiff_dir.glob("*.aiff"))
        assert len(aiffs) == 1
        head = aiffs[0].read_bytes()[:12]
        assert head[:4] == b"FORM" and head[8:12] == b"AIFF"

    def test_local_mp3_preserves_embedded_artist_and_title_without_reversal(self, tmp_path):
        mp3_path = tmp_path / "Roger Martinez - Wanna Be With You (Healing Darkness Remix).mp3"
        subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=f=440:r=44100:d=1.0", "-ac", "2",
                "-c:a", "libmp3lame", "-b:a", "128k",
                "-metadata", "title=Wanna Be With You (Roger Martinez Healing Darkness Remix)",
                "-metadata", "artist=Roger Martinez",
                "-metadata", "genre=Future Progressive",
                str(mp3_path),
            ],
            check=True,
        )
        meta = metadata_from_info(None, mp3_path, None)
        assert meta["artist"] == "Roger Martinez"
        assert meta["title"] == "Wanna Be With You (Roger Martinez Healing Darkness Remix)"
        assert meta["genre"] == "Future Progressive"

    def test_http_optional_bool_parses_false_string_correctly(self):
        assert http_api._parse_optional_bool(False) is False
        assert http_api._parse_optional_bool("false") is False
        assert http_api._parse_optional_bool("0") is False
        assert http_api._parse_optional_bool("true") is True
        assert http_api._parse_optional_bool(True) is True
        assert http_api._parse_optional_bool(None) is None

    def test_youtube_48khz_opus_webm_repairs_celt_hf_and_exports_identical_wav_aiff(self, tmp_path):
        webm_path = tmp_path / "yt_251.webm"
        subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "anoisesrc=color=white:r=48000:d=2.5:a=0.45",
                "-ac", "2", "-af", "volume=4dB",
                "-c:a", "libopus", "-b:a", "136k",
                str(webm_path),
            ],
            check=True,
        )
        meta = {
            "title": "WORLDWIDE",
            "artist": "PAWSA",
            "genre": "Tech House",
            "source_url": "https://www.youtube.com/watch?v=3--bqneed9c",
            "is_lossy": True,
            "source_codec": "opus",
            "source_bitrate": 136000,
            "sample_rate": 48000,
        }
        wav_path, wav_stats = restore_to_pcm24(
            webm_path, meta, tmp_path / "yt_wav", tmp_path, output_format="wav", allow_neural=False
        )
        aiff_path, aiff_stats = restore_to_pcm24(
            webm_path, meta, tmp_path / "yt_aiff", tmp_path, output_format="aiff", allow_neural=False
        )
        assert wav_stats["mode"] == "dsp_opus_celt_spatial_24bit"
        assert aiff_stats["mode"] == "dsp_opus_celt_spatial_24bit"
        assert wav_stats["riff_format_tag"] == "0x0001"
        assert aiff_stats["riff_format_tag"] == "FORM/AIFF"
        assert wav_stats["final_true_peak_dbtp"] <= -0.3
        assert aiff_stats["final_true_peak_dbtp"] == wav_stats["final_true_peak_dbtp"]

        w_pcm = subprocess.run(
            [FFMPEG, "-v", "error", "-i", str(wav_path), "-f", "s32le", "-c:a", "pcm_s32le", "-"],
            check=True,
            stdout=subprocess.PIPE,
        ).stdout
        a_pcm = subprocess.run(
            [FFMPEG, "-v", "error", "-i", str(aiff_path), "-f", "s32le", "-c:a", "pcm_s32le", "-"],
            check=True,
            stdout=subprocess.PIPE,
        ).stdout
        assert w_pcm == a_pcm

    def test_cleanup_unused_models_removes_legacy_universr_only(self, tmp_path, monkeypatch):
        from app import restoration

        monkeypatch.setattr(restoration, "MODEL_DIR", tmp_path)
        (tmp_path / "universr_audio.bin").write_bytes(b"old")
        (tmp_path / "universr_config.yaml").write_bytes(b"cfg")
        (tmp_path / "apollo_music.bin").write_bytes(b"keep")

        removed = restoration.cleanup_unused_models()
        assert len(removed) == 2
        assert not (tmp_path / "universr_audio.bin").exists()
        assert not (tmp_path / "universr_config.yaml").exists()
        assert (tmp_path / "apollo_music.bin").exists()

    def test_cli_setup_reports_audio_dlss_ready(self, capsys):
        from app.config import VERSION

        rc = cli.main(["setup", "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["version"] == VERSION
        assert payload["audio_dlss_ready"] is True
        assert payload["audio_dlss_python"]


