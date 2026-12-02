"""Discovery for the external media tools used by ForMyDJ."""

import os
import shutil
import subprocess


def tool(name, *, required=True):
    found = shutil.which(name)
    if found:
        return found
    for candidate in (
        f"/opt/homebrew/bin/{name}",
        f"/usr/local/bin/{name}",
        f"/usr/bin/{name}",
        f"/bin/{name}",
    ):
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate
    if not required:
        return None
    raise RuntimeError(
        f"{name} was not found. Install ffmpeg and yt-dlp "
        "(macOS: 'brew install ffmpeg yt-dlp', Windows: 'scoop install ffmpeg yt-dlp', "
        "Linux: install ffmpeg + yt-dlp)."
    )


def run(cmd):
    result = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"{cmd[0]} failed")
    return result


FFMPEG = tool("ffmpeg")
FFPROBE = tool("ffprobe")
YTDLP = tool("yt-dlp")
GZIP = tool("gzip", required=False)
