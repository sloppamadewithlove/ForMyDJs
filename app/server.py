#!/usr/bin/env python3
"""Local HTTP composition root and compatibility facade."""

import cgi
import json
import os
import shutil
import subprocess
import threading
import uuid
import webbrowser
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
    CACHE_DIR,
    DEFAULT_OUTPUT,
    STATIC,
    VERSION,
    configured_default_output,
)
from app.jobs import (
    add_warning,
    append_metadata,
    create_job,
    enqueue,
    executor,
    get_job,
    jobs,
    jobs_lock,
    metadata_lock,
    process_job,
    public_jobs,
    run_sync,
    update_job,
)
from app.media import (
    LOSSLESS_CODECS,
    LOSSY_CODECS,
    SUFFIX_ALIASES,
    _is_lossy_for_probe,
    _metadata_block_picture_b64,
    build_probe_response,
    can_passthrough,
    convert_audio,
    copy_original,
    download_source,
    ffprobe,
    friendly_source_error,
    metadata_from_info,
    normalize_suffix,
    parse_title_artist,
    probe_url,
    run_ytdlp,
    sanitize,
    unique_path,
    warnings_for,
    ytdlp_ffmpeg_args,
)
from app.tooling import FFMPEG, FFPROBE, GZIP, YTDLP, run
from app.updates import _parse_version, check_for_update, version_is_newer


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
