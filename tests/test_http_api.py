import io
import json
from unittest.mock import MagicMock

from app import http_api, server


def test_root_resolves_to_static_index():
    assert http_api.static_file("/") == http_api.STATIC_ROOT / "index.html"


def test_asset_resolves_inside_static_root():
    assert http_api.static_file("/app.js?cache=1") == http_api.STATIC_ROOT / "app.js"


def test_parent_traversal_resolves_to_missing_static_path():
    assert http_api.static_file("/../README.md") == http_api.STATIC_ROOT / "__not_found__"


def test_encoded_parent_traversal_resolves_to_missing_static_path():
    assert http_api.static_file("/%2e%2e/README.md") == http_api.STATIC_ROOT / "__not_found__"


def test_stable_server_launcher_exports_http_entrypoints():
    assert server.Handler is http_api.Handler
    assert server.choose_output_folder is http_api.choose_output_folder
    assert server.main is http_api.main


def _make_handler(body=b"{}", headers=None):
    handler = http_api.Handler.__new__(http_api.Handler)
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.headers = {"Content-Length": str(len(body)), **(headers or {})}
    handler.send_response = MagicMock()
    handler.send_header = MagicMock()
    handler.end_headers = MagicMock()
    handler.responses = []
    handler.send_json = lambda payload, status=200: handler.responses.append((status, payload))
    return handler


def test_blocks_cross_origin_post_csrf():
    body = json.dumps({"link": "https://soundcloud.com/a/b", "output_dir": "/tmp"}).encode()
    handler = _make_handler(body, headers={"Host": "127.0.0.1:8765", "Origin": "https://evil.example"})
    handler.path = "/api/jobs"
    handler.do_POST()
    assert handler.responses[-1][0] == 403


def test_blocks_dns_rebinding_host_header():
    handler = _make_handler(headers={"Host": "attacker.example:8765"})
    handler.path = "/api/jobs"
    handler.do_GET()
    assert handler.responses[-1][0] == 403


def test_rejects_non_http_url_schemes_and_flag_injection():
    for bad_url in ("file:///etc/passwd", "ftp://example.com/a.mp3", "--exec=whoami"):
        body = json.dumps({"link": bad_url, "output_dir": "/tmp"}).encode()
        handler = _make_handler(body, headers={"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765"})
        handler.path = "/api/jobs"
        handler.do_POST()
        assert handler.responses[-1][0] == 400


def test_clear_temp_cache_preserves_models_and_venv(tmp_path, monkeypatch):
    monkeypatch.setattr(http_api, "CACHE_DIR", tmp_path)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "apollo_music.bin").write_bytes(b"weights")
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "marker").write_text("ok")
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "tmp.mp3").write_bytes(b"tmp")
    (tmp_path / "update-check.json").write_text("{}")

    http_api._clear_temp_cache()
    assert (tmp_path / "models" / "apollo_music.bin").exists()
    assert (tmp_path / "venv" / "marker").exists()
    assert not (tmp_path / "uploads").exists()
    assert not (tmp_path / "update-check.json").exists()
