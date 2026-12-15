"""Tests for the Phase 4 browser worker: guards, URL bounds, tool
wiring, audit events. No real browser is launched here — the worker
is a fake. Real-browser tests live in test_browser_live.py (gated on
ORA_DOT_BROWSER_SMOKE=1)."""

import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit, browser
from ora_dot.browser import BrowserError, _validate_public_url
from ora_dot.browser_worker import (
    is_credential_field,
    is_purchase_target,
    safe_filename,
)
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


# --- Pure guards (browser_worker) ---------------------------------------


def test_credential_field_password_type():
    assert is_credential_field(field_type="password") is True
    assert is_credential_field(field_type="PASSWORD") is True
    assert is_credential_field(field_type="text") is False


def test_credential_field_name_and_id():
    assert is_credential_field(name="password") is True
    assert is_credential_field(name="user_password") is True
    assert is_credential_field(element_id="otp-code") is True
    assert is_credential_field(name="username") is False
    assert is_credential_field(name="search") is False
    assert is_credential_field(name="email") is False


def test_credential_field_autocomplete():
    assert is_credential_field(autocomplete="current-password") is True
    assert is_credential_field(autocomplete="new-password") is True
    assert is_credential_field(autocomplete="one-time-code") is True
    assert is_credential_field(autocomplete="username") is False


def test_purchase_target_words():
    assert is_purchase_target("Buy now") is True
    assert is_purchase_target("Add to cart") is True
    assert is_purchase_target("CHECKOUT") is True
    assert is_purchase_target("Place order") is True
    assert is_purchase_target("Pay now") is True
    assert is_purchase_target("Next") is False
    assert is_purchase_target("Read more") is False
    assert is_purchase_target("Buyer's guide") is False
    assert is_purchase_target("", "", "/checkout") is True
    assert is_purchase_target("", "", "/products/123") is False


def test_safe_filename():
    assert safe_filename("../etc/passwd") == "passwd"
    assert safe_filename("a/b/c.txt") == "c.txt"
    assert safe_filename("") == "download"
    assert safe_filename("..") == "download"
    assert safe_filename("my file (1).pdf") == "my_file_1_.pdf"
    assert safe_filename("report") == "report"


# --- URL bounds (browser) -----------------------------------------------


def _fake_public_getaddrinfo(host, port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 0))]


def test_public_url_ok(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    _validate_public_url("https://example.com/page")  # must not raise


def test_benchmark_range_allowed(monkeypatch):
    # 198.18.0.0/15 is the benchmarking range, not a LAN range — some
    # sandboxes / NATs resolve public names into it (this VM does).
    def _bench(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("198.18.172.23", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _bench)
    _validate_public_url("https://example.com/page")  # must not raise


def test_cgnat_rejected(monkeypatch):
    def _cgnat(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("100.64.0.1", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _cgnat)
    with pytest.raises(BrowserError):
        _validate_public_url("https://example.com/")


def test_non_http_scheme_rejected():
    with pytest.raises(BrowserError):
        _validate_public_url("file:///etc/passwd")
    with pytest.raises(BrowserError):
        _validate_public_url("javascript:alert(1)")
    with pytest.raises(BrowserError):
        _validate_public_url("data:text/html,hi")


def test_localhost_rejected():
    with pytest.raises(BrowserError):
        _validate_public_url("http://localhost:8899/api/health")
    with pytest.raises(BrowserError):
        _validate_public_url("http://127.0.0.1:8899/")
    with pytest.raises(BrowserError):
        _validate_public_url("http://192.168.1.10/")


def test_unresolvable_host_rejected(monkeypatch):
    def _boom(host, port, *args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    with pytest.raises(BrowserError):
        _validate_public_url("https://does-not-exist.invalid/")


# --- Tool wiring with a fake worker --------------------------------------


class FakeWorker:
    """Stands in for BrowserWorker: records calls, returns canned pages."""

    def __init__(self):
        self.calls = []
        self.running = True
        self.stopped = False

    def start(self):
        self.running = True

    def stop(self):
        self.stopped = True
        self.running = False

    def open(self, url):
        self.calls.append(("open", url))
        return {"ok": True, "title": "Example Domain", "url": url,
                "text": "This domain is for use in documentation examples."}

    def read(self):
        self.calls.append(("read",))
        return {"ok": True, "title": "Example Domain",
                "url": "https://example.com/",
                "text": "This domain is for use in documentation examples."}

    def click(self, selector):
        self.calls.append(("click", selector))
        return {"ok": True, "url": "https://example.com/next",
                "title": "Example Domain"}

    def fill(self, selector, value, allow_credentials):
        self.calls.append(("fill", selector, value, allow_credentials))
        return {"ok": True, "url": "https://example.com/form"}

    def download(self, url, downloads_dir):
        self.calls.append(("download", url, str(downloads_dir)))
        target = Path(downloads_dir) / "file.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"hello-download")
        return {"ok": True, "path": str(target), "filename": "file.txt",
                "bytes": 14}

    def status(self):
        return {"ok": True, "running": True,
                "url": "https://example.com/", "title": "Example Domain"}


@pytest.fixture
def fake_worker(monkeypatch):
    fake = FakeWorker()
    monkeypatch.setattr(browser, "_WORKER", fake)
    return fake


@pytest.fixture
def public_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)


def test_browser_open_tool_audited(tmp_path, fake_worker, public_dns):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "browser_open", {"url": "https://example.com/"})
    assert r["ok"] is True
    assert r["title"] == "Example Domain"
    assert "documentation examples" in r["text"]
    assert fake_worker.calls == [("open", "https://example.com/")]
    events = audit.list_events(db)
    assert any(e["kind"] == "tool" and e["action"] == "browser_open"
               for e in events)
    assert any(e["kind"] == "browser" and e["action"] == "open"
               and "example.com" in e["target"] for e in events)
    # Page text is in the tool result, never in the audit detail.
    browser_events = [e for e in events if e["kind"] == "browser"]
    assert "documentation examples" not in browser_events[0]["detail"]


def test_browser_read_and_click(tmp_path, fake_worker):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "browser_read", {})
    assert r["ok"] is True
    r = run_tool(db, settings, "browser_click", {"selector": "a.next"})
    assert r["ok"] is True
    assert r["url"] == "https://example.com/next"
    assert fake_worker.calls == [("read",), ("click", "a.next")]


def test_browser_fill_passes_allow_credentials(tmp_path, fake_worker):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "browser_fill",
                 {"selector": "#name", "value": "Teji"})
    assert r["ok"] is True
    assert fake_worker.calls == [("fill", "#name", "Teji", False)]
    # Phase 7 (spec change, ordered by the plan): the password hard
    # block. allow_credentials is dead for the page driver — the call is
    # refused before the worker sees it, so the flag never reaches it.
    r = run_tool(db, settings, "browser_fill",
                 {"selector": "#pw", "value": "x", "allow_credentials": True})
    assert r["ok"] is False
    assert r["refused_by"] == "password-hard-block"
    assert fake_worker.calls == [("fill", "#name", "Teji", False)]


def test_browser_open_bad_url_never_reaches_worker(
        tmp_path, fake_worker, public_dns):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "browser_open", {"url": "file:///etc/passwd"})
    assert r["ok"] is False
    assert fake_worker.calls == []
    events = audit.list_events(db)
    assert any(e["kind"] == "browser" and e["status"] == "failed"
               for e in events)


def test_browser_download_lands_in_downloads(tmp_path, fake_worker, public_dns):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "browser_download",
                 {"url": "https://example.com/file.txt"})
    assert r["ok"] is True
    assert r["filename"] == "file.txt"
    assert (tmp_path / "downloads" / "file.txt").read_bytes() == b"hello-download"


def test_browser_download_outside_downloads_refused(
        tmp_path, fake_worker, public_dns, monkeypatch):
    db, settings = _setup(tmp_path)

    def _evil_download(url, downloads_dir):
        return {"ok": True, "path": "/etc/passwd", "filename": "passwd",
                "bytes": 10}

    monkeypatch.setattr(fake_worker, "download", _evil_download)
    r = run_tool(db, settings, "browser_download",
                 {"url": "https://example.com/file.txt"})
    assert r["ok"] is False
    assert "outside the downloads folder" in r["error"]


def test_browser_close_stops_worker(tmp_path, fake_worker):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "browser_close", {})
    assert r["ok"] is True
    assert r["closed"] is True
    assert fake_worker.stopped is True


def test_browser_status_no_worker(tmp_path, monkeypatch):
    _, settings = _setup(tmp_path)
    monkeypatch.setattr(browser, "_WORKER", None)
    status = browser.browser_status(settings)
    assert status["running"] is False
    assert status["downloads_dir"] == str(tmp_path / "downloads")
