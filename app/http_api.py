"""Local static-file server and JSON API for the browser/WebKit UI."""

import cgi
import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from app.config import CACHE_DIR, DEFAULT_OUTPUT, STATIC, configured_default_output
from app.jobs import enqueue, public_jobs
from app.media import probe_url, sanitize
from app.updates import check_for_update


STATIC_ROOT = STATIC.resolve()
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_local_host_header(host_header):
    """Ensure the HTTP Host header points only to localhost (blocks DNS-rebinding)."""
    if not host_header:
        return True
    candidate = str(host_header).strip().lower()
    parsed = urlparse(f"http://{candidate}")
    return (parsed.hostname or "").lower() in LOCAL_HOSTS


def _is_local_origin(value):
    """Ensure Origin/Referer headers on mutating POSTs come only from localhost (blocks CSRF)."""
    if not value:
        return True
    parsed = urlparse(str(value).strip())
    return parsed.scheme in {"http", "https"} and (parsed.hostname or "").lower() in LOCAL_HOSTS


def _is_valid_http_url(url):
    """Allow only http(s) URLs and block leading-dash flag injection into yt-dlp."""
    text = (url or "").strip()
    if not text or text.startswith("-"):
        return False
    parsed = urlparse(text)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _clear_temp_cache():
    """Clear temporary uploads and metadata caches without deleting verified AI models or venv."""
    shutil.rmtree(CACHE_DIR / "uploads", ignore_errors=True)
    for pattern in ("metadata-*.jsonl*", "metadata-active.jsonl", "update-check.json"):
        for item in CACHE_DIR.glob(pattern):
            try:
                item.unlink()
            except OSError:
                pass


def _parse_optional_bool(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return None


def static_file(request_path):
    """Resolve a URL path inside the bundled static root.

    Traversal attempts resolve to a guaranteed-missing path under the root so
    `SimpleHTTPRequestHandler` returns 404 without exposing another directory.
    """
    relative = unquote(urlparse(request_path).path).lstrip("/") or "index.html"
    candidate = (STATIC_ROOT / relative).resolve()
    try:
        candidate.relative_to(STATIC_ROOT)
    except ValueError:
        return STATIC_ROOT / "__not_found__"
    return candidate


def choose_output_folder(current_path):
    configured_output = configured_default_output()
    if configured_output:
        return str(configured_output)

    default_path = Path(current_path or DEFAULT_OUTPUT).expanduser()
    if not default_path.exists():
        default_path = default_path.parent if default_path.parent.exists() else Path.home()

    if sys.platform != "darwin":
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            chosen = filedialog.askdirectory(
                title="Choose ForMyDJ output folder",
                initialdir=str(default_path),
            )
            root.destroy()
            return chosen.rstrip("/\\") or None
        except Exception as exc:
            raise RuntimeError(
                "Could not open folder picker on this OS. Set FORMYDJ_OUTPUT_DIR or use the CLI (--output)."
            ) from exc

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
        return str(static_file(path))

    def end_headers(self):
        # This is a localhost desktop wrapper — there is no benefit to caching,
        # and a stale WebView cache means an app update shows the old UI. Force
        # every response fresh so updates always take effect immediately.
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'",
        )
        super().end_headers()

    def _reject_if_untrusted_request(self, *, require_local_origin=False):
        headers = getattr(self, "headers", None)
        if not headers:
            return False
        host_header = headers.get("Host")
        if host_header and not _is_local_host_header(host_header):
            self.send_json({"error": "Forbidden host"}, 403)
            return True
        if require_local_origin:
            origin = headers.get("Origin")
            if origin and not _is_local_origin(origin):
                self.send_json({"error": "Cross-origin requests are not allowed"}, 403)
                return True
            referer = headers.get("Referer")
            if referer and not _is_local_origin(referer):
                self.send_json({"error": "Cross-origin requests are not allowed"}, 403)
                return True
        return False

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
        if self._reject_if_untrusted_request():
            return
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
            if not _is_valid_http_url(url):
                self.send_json({"error": "Only http:// and https:// links are supported."}, 400)
                return
            try:
                self.send_json(probe_url(url))
            except Exception as exc:
                self.send_json({"error": str(exc)}, 502)
            return
        return super().do_GET()

    def do_POST(self):
        if self._reject_if_untrusted_request(require_local_origin=True):
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/jobs":
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            link = (payload.get("link") or "").strip()
            output_format = (payload.get("format") or "aiff").lower()
            output_dir = (payload.get("output_dir") or "").strip()
            restore = payload.get("restore")
            if not link:
                self.send_json({"error": "Missing link"}, 400)
                return
            if not _is_valid_http_url(link):
                self.send_json({"error": "Only http:// and https:// links are supported."}, 400)
                return
            if not output_dir:
                self.send_json({"error": "Choose an output folder before downloading."}, 400)
                return
            if output_format not in {"wav", "aiff", "mp3", "original"}:
                self.send_json({"error": f"Unsupported format: {output_format}"}, 400)
                return
            restore = _parse_optional_bool(restore)
            self.send_json({"job": enqueue("url", link, output_format, output_dir, restore=restore)})
            return

        if parsed.path == "/api/upload":
            form = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ={
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": self.headers.get("Content-Type"),
            })
            output_format = (form.getfirst("format") or "aiff").lower()
            output_dir = (form.getfirst("output_dir") or "").strip()
            restore = _parse_optional_bool(form.getfirst("restore"))
            file_item = form["file"] if "file" in form else None
            if file_item is None or not file_item.filename:
                self.send_json({"error": "Missing file"}, 400)
                return
            if not output_dir:
                self.send_json({"error": "Choose an output folder before converting."}, 400)
                return
            if output_format not in {"wav", "aiff", "mp3", "original"}:
                self.send_json({"error": f"Unsupported format: {output_format}"}, 400)
                return
            upload_dir = CACHE_DIR / "uploads" / uuid.uuid4().hex
            upload_dir.mkdir(parents=True, exist_ok=True)
            upload_path = upload_dir / sanitize(file_item.filename)
            with upload_path.open("wb") as handle:
                shutil.copyfileobj(file_item.file, handle)
            self.send_json({"job": enqueue("file", str(upload_path), output_format, output_dir, restore=restore)})
            return

        if parsed.path == "/api/cache/clear":
            _clear_temp_cache()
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
