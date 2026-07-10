"""Discovery for the external media tools used by ForMyDJ."""

import os


def tool(name):
    for candidate in (
        f"/opt/homebrew/bin/{name}",
        f"/usr/local/bin/{name}",
        f"/usr/bin/{name}",
        f"/bin/{name}",
    ):
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError(f"{name} was not found. Install it with Homebrew.")


FFMPEG = tool("ffmpeg")
FFPROBE = tool("ffprobe")
YTDLP = tool("yt-dlp")
GZIP = tool("gzip")
