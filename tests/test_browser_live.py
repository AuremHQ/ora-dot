"""Live browser tests — a REAL Chromium worker (not run by default).

Run:  ORA_DOT_BROWSER_SMOKE=1 pytest tests/test_browser_live.py -s

What runs here:
- A local HTTP server (127.0.0.1) for deterministic tests: open/read,
  credential-fill refusal, purchase-click refusal, download.
- One real public fetch of https://example.com through the worker.

VM note: this VM's sandbox egress proxy refuses Chromium's direct
connections (0-byte responses) while accepting plain sockets, and it
intercepts TLS with its own CA. The public-fetch test therefore runs
a tiny test-only relay (``_Shim`` below): Chromium talks to the relay
on localhost, the relay forwards the CONNECT through a plain socket
to the real egress proxy. ``ORA_DOT_BROWSER_IGNORE_HTTPS_ERRORS=1``
is set for that test only, because Chromium does not trust the
sandbox's intercepting CA. On a real PC there is no egress proxy and
no relay is needed — the worker connects directly with strict TLS.
"""

import base64
import contextlib
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

pytestmark = pytest.mark.skipif(
    os.environ.get("ORA_DOT_BROWSER_SMOKE") != "1",
    reason="set ORA_DOT_BROWSER_SMOKE=1 to run against a real browser",
)

from ora_dot import audit, browser
from ora_dot.config import Settings
from ora_dot.database import Database

PAGE_HTML = """<html><head><title>Test Page</title></head><body>
<h1>Test Page</h1><p>hello from the local test page</p>
<form><input id="name" name="name" type="text">
<input id="pw" name="password" type="password"></form>
<button id="buy">Buy now</button>
<a id="next" href="/page2">Next page</a>
</body></html>"""

PAGE2_HTML = ("<html><head><title>Second Page</title></head><body>"
              "<h1>Second page</h1></body></html>")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output quiet
        pass

    def do_GET(self):
        if self.path == "/":
            body = PAGE_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/page2":
            body = PAGE2_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/file.txt":
            body = b"hello-download"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header(
                "Content-Disposition", 'attachment; filename="hello.txt"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


@pytest.fixture
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _stop_worker():
    yield
    browser.close_worker()


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def _splice(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _Shim:
    """Test-only CONNECT relay for this VM (see the module docstring).

    Listens on 127.0.0.1; for each CONNECT, opens a plain-socket
    CONNECT to the real egress proxy and splices the bytes through.
    """

    def __init__(self, egress_url: str):
        parsed = urlparse(egress_url)
        self.egress = (parsed.hostname, parsed.port or 3128)
        if parsed.username:
            self.auth = base64.b64encode(
                f"{unquote(parsed.username)}:"
                f"{unquote(parsed.password or '')}".encode()).decode()
        else:
            self.auth = ""
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(32)
        self.sock.settimeout(1)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                client, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,),
                             daemon=True).start()

    def stop(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def _handle(self, client):
        try:
            # A dead relayed socket is fine.
            with contextlib.suppress(OSError, RuntimeError):
                client.settimeout(20)
                buf = b""
                while b"\r\n\r\n" not in buf and len(buf) < 65536:
                    chunk = client.recv(4096)
                    if not chunk:
                        client.close()
                        return
                    buf += chunk
                head, _, rest = buf.partition(b"\r\n\r\n")
                parts = head.split(b"\r\n")[0].decode("latin1").split(" ")
                if len(parts) < 2 or parts[0] != "CONNECT":
                    client.sendall(b"HTTP/1.1 501 Not Implemented\r\n\r\n")
                    client.close()
                    return
                hostport = parts[1]
                up = socket.create_connection(self.egress, timeout=20)
                auth = (f"Proxy-Authorization: Basic {self.auth}\r\n"
                        if self.auth else "")
                up.sendall(
                    f"CONNECT {hostport} HTTP/1.1\r\nHost: {hostport}\r\n{auth}"
                    "Proxy-Connection: Keep-Alive\r\n\r\n".encode())
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = up.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
                if b"200" not in resp.split(b"\r\n")[0]:
                    client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    client.close()
                    up.close()
                    return
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    up.sendall(rest)
                t1 = threading.Thread(target=_splice, args=(client, up),
                                      daemon=True)
                t2 = threading.Thread(target=_splice, args=(up, client),
                                      daemon=True)
                t1.start()
                t2.start()
                t1.join()
                t2.join()
                up.close()
        finally:
            try:
                client.close()
            except OSError:
                pass


# --- Local-server tests (real worker, real Chromium) --------------------


def test_live_open_and_read(tmp_path, local_server):
    _, settings = _setup(tmp_path)
    worker = browser.get_worker(settings)
    result = worker.open(f"http://127.0.0.1:{local_server}/")
    assert result["ok"] is True
    assert result["title"] == "Test Page"
    assert "hello from the local test page" in result["text"]
    result = worker.read()
    assert result["ok"] is True
    assert "hello from the local test page" in result["text"]


def test_live_password_fill_refused_then_allowed(tmp_path, local_server):
    _, settings = _setup(tmp_path)
    worker = browser.get_worker(settings)
    worker.open(f"http://127.0.0.1:{local_server}/")
    refused = worker.fill("#pw", "secret123", allow_credentials=False)
    assert refused["ok"] is False
    assert "login" in refused["error"]
    allowed = worker.fill("#pw", "secret123", allow_credentials=True)
    assert allowed["ok"] is True
    named = worker.fill("#name", "Teji", allow_credentials=False)
    assert named["ok"] is True


def test_live_purchase_click_refused_then_normal_click(tmp_path, local_server):
    _, settings = _setup(tmp_path)
    worker = browser.get_worker(settings)
    worker.open(f"http://127.0.0.1:{local_server}/")
    refused = worker.click("#buy")
    assert refused["ok"] is False
    assert "purchase" in refused["error"]
    ok = worker.click("#next")
    assert ok["ok"] is True
    assert ok["url"].endswith("/page2")


def test_live_download(tmp_path, local_server):
    _, settings = _setup(tmp_path)
    worker = browser.get_worker(settings)
    result = worker.download(f"http://127.0.0.1:{local_server}/file.txt",
                             settings.downloads_dir)
    assert result["ok"] is True
    assert result["filename"] == "hello.txt"
    assert (settings.downloads_dir / "hello.txt").read_bytes() == b"hello-download"


# --- Real public fetch ----------------------------------------------------


def test_live_public_fetch(tmp_path, monkeypatch):
    """The smoke test: a real page fetch through the real worker."""
    db, settings = _setup(tmp_path)
    real_proxy = (os.environ.get("https_proxy")
                  or os.environ.get("HTTPS_PROXY"))
    shim = None
    if real_proxy:
        # This VM: relay through the test-only shim (see docstring).
        shim = _Shim(real_proxy)
        monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{shim.port}")
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{shim.port}")
        monkeypatch.setenv("ORA_DOT_BROWSER_IGNORE_HTTPS_ERRORS", "1")
    try:
        browser.close_worker()
        result = browser.open_page(db, settings, "https://example.com/")
        assert result["ok"] is True, result
        assert result["title"] == "Example Domain"
        assert "This domain is for use in documentation examples" in result["text"]
        events = audit.list_events(db)
        assert any(e["kind"] == "browser" and e["action"] == "open"
                   and e["status"] == "ok" for e in events)
    finally:
        if shim is not None:
            shim.stop()


def test_live_ddgs_search(tmp_path):
    """One real web search through ddgs (no browser needed) — the
    no-refusal lane's live proof that the library works from here.
    Skipped by default with the rest of this file.

    VM quirk: ddgs (primp) reads the egress proxy from the env, so
    run this one WITH the proxy vars set — the usual cleared-proxy
    pytest run breaks its DNS on this VM. On a real PC there is no
    proxy, so nothing special is needed there."""
    from ora_dot.tools import run_tool

    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    r = run_tool(db, settings, "web_search",
                 {"query": "weather Brampton", "max_results": 3})
    assert r["ok"] is True
    assert r["results"], "ddgs returned no results"
    assert r["results"][0]["url"].startswith("http")
