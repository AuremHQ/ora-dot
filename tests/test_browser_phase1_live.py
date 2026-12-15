"""Phase 1, against a REAL Chromium and a local test site.

Opt-in like the other live browser tests (CI has no Chromium):
    ORA_DOT_BROWSER_SMOKE=1 python -m pytest tests/test_browser_phase1_live.py

Flow 2 in miniature: open a page, TYPE in the search box with Enter,
get the result page's title and text back in the same reply.
"""
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

pytestmark = pytest.mark.skipif(
    os.environ.get("ORA_DOT_BROWSER_SMOKE") != "1",
    reason="set ORA_DOT_BROWSER_SMOKE=1 to run against a real browser",
)

from ora_dot import browser
from ora_dot.config import Settings

HOME = ("<html><head><title>Search Home</title></head><body>"
        "<form action='/search' method='get'>"
        "<input id='q' name='q' type='text'>"
        "<button id='go' type='submit'>Search</button></form>"
        "<a id='nt' target='_blank' href='/search?q=newtab'>open in new tab</a>"
        "</body></html>")


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/search":
            q = parse_qs(u.query).get("q", [""])[0]
            body = (f"<html><head><title>Results for {q}</title></head>"
                    f"<body><h1>Top result for {q}</h1></body></html>")
        else:
            body = HOME
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def site():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def worker(tmp_path):
    # headless-only machine: no desktop in the sandbox / CI
    s = Settings(data_dir=tmp_path, workdir=tmp_path, browser_headed=False)
    w = browser.BrowserWorker(s)
    w.start(headed=False)
    yield w
    w.stop()


def test_fill_with_enter_submits_and_replies_with_the_result_page(worker, site):
    worker.open(site + "/")
    r = worker.fill("#q", "ora dot", False, press_enter=True)
    assert r["ok"] is True
    assert r["title"] == "Results for ora dot"
    assert r["url"].endswith("/search?q=ora+dot")
    assert "Top result for ora dot" in r["text"]
    assert r["headed"] is False


def test_fill_without_enter_does_not_submit(worker, site):
    worker.open(site + "/")
    r = worker.fill("#q", "typed only", False)
    assert r["ok"] is True
    assert r["url"].rstrip("/") == site
    assert r["title"] == "Search Home"


def test_click_reply_carries_title_url_and_text(worker, site):
    worker.open(site + "/")
    worker.fill("#q", "clicked", False)
    r = worker.click("#go")
    assert r["ok"] is True
    assert r["title"] == "Results for clicked"
    assert "Top result for clicked" in r["text"]


def test_a_failing_action_reports_an_error_not_a_blank(worker, site):
    worker.open(site + "/")
    r = worker.click("#does-not-exist")
    assert r["ok"] is False and r["error"]
