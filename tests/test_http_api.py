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
