"""Source acquisition, media inspection, and output encoding."""

import base64
import json
import re
import struct
import subprocess
from pathlib import Path
from urllib.parse import urlparse, urlsplit

from app.config import PROBE_TIMEOUT_SECONDS
from app.tooling import FFMPEG, FFPROBE, YTDLP, run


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
    raw_tags = {}
    if isinstance(audio.get("tags"), dict):
        raw_tags.update(audio["tags"])
    if isinstance(fmt.get("tags"), dict):
        raw_tags.update(fmt["tags"])
    tags = {
        str(k).strip().lower(): v.strip()
        for k, v in raw_tags.items()
        if isinstance(v, str) and v.strip()
    }
    return {
        "duration": float(fmt["duration"]) if fmt.get("duration") else None,
        "codec": audio.get("codec_name"),
        "bitrate": int(audio.get("bit_rate") or fmt.get("bit_rate") or 0) or None,
        "channel_layout": audio.get("channel_layout"),
        "sample_rate": int(audio.get("sample_rate") or 0) or None,
        "tags": tags,
    }


def metadata_from_info(info_path, audio_path, source_url=None):
    info = {}
    if info_path and Path(info_path).exists():
        info = json.loads(Path(info_path).read_text())

    probe = ffprobe(audio_path)
    tags = probe.get("tags") or {}
    filename_title, filename_artist = parse_title_artist(Path(audio_path).stem)
    codec = (probe.get("codec") or "").lower()

    title = info.get("title") or tags.get("title") or filename_title
    artist = (
        info.get("artist")
        or info.get("creator")
        or tags.get("artist")
        or tags.get("album_artist")
        or info.get("uploader")
        or filename_artist
    )
    return {
        "title": title,
        "artist": artist,
        "album": info.get("album") or tags.get("album"),
        "genre": info.get("genre") or tags.get("genre"),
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


DEFAULT_FORMAT = "ba/best"
NON_DRC_FILTER = "[format_id!*=?-drc][format_note!~=?'(?i)\\bDRC\\b']"
YOUTUBE_FORMAT = f"ba{NON_DRC_FILTER}/best{NON_DRC_FILTER}/{DEFAULT_FORMAT}"


def source_format(url: str) -> str:
    """Keep yt-dlp quality sorting while excluding YouTube DRC ('Stable Volume') streams unless no clean stream exists."""
    candidate = url if "://" in (url or "") or str(url or "").startswith("//") else f"//{url or ''}"
    try:
        host = (urlsplit(candidate).hostname or "").lower().rstrip(".")
    except ValueError:
        return DEFAULT_FORMAT
    for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com"):
        if host == domain or host.endswith("." + domain):
            return YOUTUBE_FORMAT
    return DEFAULT_FORMAT


def download_source(url, workdir):
    output_template = str(workdir / "source.%(ext)s")
    run_ytdlp([
        YTDLP,
        "--no-playlist",
        "--ignore-config",
        *ytdlp_ffmpeg_args(),
        "-f", source_format(url),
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
