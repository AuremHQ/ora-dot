"""Live tests for the Obscura browser engine.

Gated on ORA_DOT_BROWSER_SMOKE=1, like tests/test_browser_live.py.
Needs the real Obscura v0.2.8 binary: point ORA_DOT_OBSCURA_PATH at
it, or put `obscura` on PATH; the tests skip otherwise.

Sandbox notes (this VM only, not the product): Obscura honors the
`https_proxy` env vars, but its SSRF guard blocks the egress proxy
hostname (it resolves to a ULA address), so the tests set
OBSCURA_ALLOW_PRIVATE_NETWORK=1. A real PC has no egress proxy and
needs no such setting. Loopback pages also need that flag, which is
why the local server tests set it too.
"""

from __future__ import annotations

import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from ora_dot import browser
from ora_dot.config import Settings
from ora_dot.database import Database

pytestmark = pytest.mark.skipif(
    os.environ.get("ORA_DOT_BROWSER_SMOKE") != "1",
    reason="live browser test (needs ORA_DOT_BROWSER_SMOKE=1)",
)

PAGE_HTML = """<html><head><title>Test Page</title></head><body>
<h1>Test Page</h1><p>hello from the test page</p>
<form><input id="name" name="name" type="text">
<input id="pw" name="password" type="password"></form>
<button id="buy">Buy now</button>
<a id="next" href="/page2">Next page</a>
</body></html>"""

PAGE2_HTML = "<html><head><title>Second</title></head><body>second</body></html>"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/page2":
            body = PAGE2_HTML.encode()
        elif self.path == "/file.txt":
            body = b"hello-download"
        else:
            body = PAGE_HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if self.path != "/file.txt" else "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def _stop_worker():
    yield
    browser.close_worker()


@pytest.fixture(autouse=True)
def _allow_private_network(monkeypatch):
    # VM-only: Obscura's SSRF guard blocks the egress proxy hostname
    # and loopback fetches without this flag.
    monkeypatch.setenv("OBSCURA_ALLOW_PRIVATE_NETWORK", "1")


@pytest.fixture
def obscura_binary():
    path = os.environ.get("ORA_DOT_OBSCURA_PATH") or shutil.which("obscura")
    if not path:
        pytest.skip("no Obscura binary (set ORA_DOT_OBSCURA_PATH)")
    return path


@pytest.fixture
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def obscura_settings(tmp_path, obscura_binary):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    settings.browser_engine = "obscura"
    settings.obscura_path = obscura_binary
    return settings


def test_live_obscura_public_fetch(tmp_path, obscura_settings, _stop_worker):
    db = Database(tmp_path / "dot.db")
    result = browser.open_page(db, obscura_settings, "https://example.com/")
    assert result["ok"] is True
    assert result["title"] == "Example Domain"
    assert "This domain is for use in" in result["text"]
    status = browser.browser_status(obscura_settings)
    assert status["engine"] == "obscura"


def test_live_obscura_local_open_read_fill(tmp_path, obscura_settings, local_server, _stop_worker):
    worker = browser.get_worker(obscura_settings)
    opened = worker.open(local_server)
    assert opened["ok"] is True
    assert opened["title"] == "Test Page"
    read = worker.read()
    assert read["ok"] is True
    assert "hello from the test page" in read["text"]
    assert read["engine"] == "obscura"
    assert worker.fill("#name", "Teji", False)["ok"] is True
    assert worker.fill("#pw", "secret", False)["ok"] is False


def test_live_obscura_click_js_fallback(tmp_path, obscura_settings, local_server, _stop_worker):
    # The #next link sits right after a <button>; Obscura v0.2.8 lays
    # that element out with a zero rect, so Playwright's click
    # actionability check fails. The worker must fall back to a JS
    # click for the obscura engine and say so in the reply.
    worker = browser.get_worker(obscura_settings)
    worker.open(local_server)
    result = worker.click("#next")
    assert result["ok"] is True
    assert result["url"].endswith("/page2")
    assert result["via"] == "js-click"


def test_live_obscura_screenshot(tmp_path, obscura_settings, _stop_worker):
    db = Database(tmp_path / "dot.db")
    browser.open_page(db, obscura_settings, "https://example.com/")
    shot = browser.capture_page_screenshot(obscura_settings)
    assert shot["ok"] is True
    assert len(shot["png_bytes"]) > 0


def test_live_obscura_download(tmp_path, obscura_settings, local_server, _stop_worker):
    worker = browser.get_worker(obscura_settings)
    worker.open(local_server)
    result = worker.download(local_server + "file.txt", tmp_path)
    assert result["ok"] is True
    assert result["filename"] == "file.txt"
    assert (tmp_path / "file.txt").read_bytes() == b"hello-download"


def test_live_obscura_falls_back_to_chromium(tmp_path, local_server, _stop_worker):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    settings.browser_engine = "obscura"
    settings.obscura_path = "/nonexistent/obscura-xyz"
    worker = browser.get_worker(settings)
    status = browser.browser_status(settings)
    assert status["engine"] == "chromium"
    opened = worker.open(local_server)
    assert opened["ok"] is True
    assert opened["title"] == "Test Page"
