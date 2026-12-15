"""Phase 5: click / fill from chat BY NUMBER (from browser_snapshot),
stale numbers refused, Enter after typing, the tools offered in chat."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser, gates, skills, snapshot
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool

SEL = '[data-ora-ref="12"]'


def _setup(tmp_path):
    return (Database(tmp_path / "t.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


class Driver:
    """Fake worker: ref 12 is fresh while self.page == 'p1'."""

    def __init__(self):
        self.page = "p1"
        self.calls = []

    def resolve_ref(self, n, snapshot_id):
        self.calls.append(("ref", n, snapshot_id))
        if self.page != "p1" or int(n) != 12:
            return {"ok": False, "error": snapshot.STALE_MESSAGE, "stale": True}
        return {"ok": True, "n": 12, "selector": SEL,
                "element": {"tag": "BUTTON", "text": "Search",
                            "aria_label": "", "href": ""},
                "url": "https://e.test/", "title": "T"}

    def describe(self, selector):
        return {"ok": True, "url": "https://e.test/", "title": "T",
                "element": {"tag": "BUTTON", "text": "Search",
                            "aria_label": "", "href": "", "type": "",
                            "name": "", "id": ""}}

    def click(self, selector):
        self.calls.append(("click", selector))
        return {"ok": True, "url": "https://e.test/r", "title": "R"}

    def fill(self, selector, value, allow_credentials, press_enter=False):
        self.calls.append(("fill", selector, value, press_enter))
        return {"ok": True, "url": "https://e.test/r", "title": "R"}


@pytest.fixture
def drv(monkeypatch):
    d = Driver()
    monkeypatch.setattr(browser, "get_driver", lambda s, b=None: d)
    return d


def acts(d):
    return [c for c in d.calls if c[0] in ("click", "fill")]


# --- by number ------------------------------------------------------------
def test_click_by_number_clicks_the_resolved_element(tmp_path, drv):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "browser_click", {"ref": 12, "snapshot_id": "s1"})
    assert r["ok"] is True
    assert acts(drv) == [("click", SEL)]


def test_fill_by_number_with_enter(tmp_path, drv):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "browser_fill",
                 {"ref": 12, "snapshot_id": "s1", "value": "ora dot",
                  "press_enter": True})
    assert r["ok"] is True
    assert acts(drv) == [("fill", SEL, "ora dot", True)]


def test_stale_number_is_refused_and_nothing_runs(tmp_path, drv):
    drv.page = "p2"
    db, s = _setup(tmp_path)
    for name, extra in (("browser_click", {}), ("browser_fill", {"value": "x"})):
        r = run_tool(db, s, name, {"ref": 12, "snapshot_id": "s1", **extra},
                     gate=gates.Gate.chat(run_id="r"))
        assert r["ok"] is False and "browser_snapshot" in r["error"]
        assert r.get("approval_id") is None  # no card for a stale number
    assert acts(drv) == []


@pytest.mark.parametrize("bad", ['5"] , body [x', "abc", -1, 0, None, "12; rm",
                                  10**15, 1.5, [], {}])
def test_hostile_or_bad_numbers_never_reach_the_page(tmp_path, drv, bad):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "browser_click", {"ref": bad, "snapshot_id": "s1"})
    assert r["ok"] is False
    assert acts(drv) == []


def test_number_wins_over_a_smuggled_selector(tmp_path, drv):
    db, s = _setup(tmp_path)
    run_tool(db, s, "browser_click",
             {"ref": 12, "snapshot_id": "s1", "selector": "#buy-now"})
    assert acts(drv) == [("click", SEL)]


def test_chat_gets_a_card_naming_the_element_then_runs_on_approve(tmp_path, drv):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "browser_click", {"ref": 12, "snapshot_id": "s1"},
                 gate=gates.Gate.chat(run_id="r"))
    assert "needs approval" in r["error"] and acts(drv) == []
    assert "Search" in json.dumps(r["approval"])  # real element on the card
    ex = lambda tool, args: run_tool(db, s, tool, args,
                                     gate=None)
    out = gates.approve(db, s, r["approval_id"], executor=ex)
    assert out["ok"] and acts(drv) == [("click", SEL)]


def test_page_changes_between_card_and_approve_is_blocked(tmp_path, drv):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "browser_click", {"ref": 12, "snapshot_id": "s1"},
                 gate=gates.Gate.chat(run_id="r"))
    drv.page = "p2"  # the page moved while the card waited
    ex = lambda tool, args: run_tool(db, s, tool, args,
                                     gate=None)
    out = gates.approve(db, s, r["approval_id"], executor=ex)
    assert acts(drv) == []
    assert out["result"]["ok"] is False


def test_selector_path_still_works(tmp_path, drv):
    db, s = _setup(tmp_path)
    run_tool(db, s, "browser_click", {"selector": "#go"})
    assert acts(drv) == [("click", "#go")]


# --- what chat is offered ------------------------------------------------
def test_schemas_allow_number_or_selector():
    by = {t["function"]["name"]: t["function"]["parameters"] for t in TOOL_SCHEMAS}
    for n in ("browser_click", "browser_fill"):
        props = by[n]["properties"]
        assert "ref" in props and "snapshot_id" in props and "selector" in props
        assert "selector" not in by[n].get("required", [])
    assert "press_enter" in by["browser_fill"]["properties"]


def test_chat_has_the_browser_hands():
    allowed = skills.allowed_tools("general-assistant")
    for t in ("browser_snapshot", "browser_click", "browser_fill",
              "browser_download", "browser_screenshot", "browser_close"):
        assert t in allowed, t


def test_browser_agent_and_chat_share_one_tool_set():
    ga = skills.allowed_tools("general-assistant")
    ba = skills.allowed_tools("browser-agent")
    assert ba <= ga | {"browser_snapshot"}


# --- opt-in: real Chromium, Flow 2 (search from chat by number) ----------
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LIVE = os.environ.get("ORA_DOT_BROWSER_SMOKE") == "1"


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/search":
            q = parse_qs(u.query).get("q", [""])[0]
            body = (f"<html><head><title>Results for {q}</title></head>"
                    f"<body><h1>Top result for {q}</h1></body></html>")
        else:
            body = ("<html><head><title>Home</title></head><body>"
                    "<form action='/search'><input name=q placeholder='Search'>"
                    "<button>Go</button></form></body></html>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a):
        pass


@pytest.mark.skipif(not LIVE, reason="set ORA_DOT_BROWSER_SMOKE=1")
def test_live_chat_search_by_number_returns_the_result_title(tmp_path, monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    s = Settings(data_dir=tmp_path, workdir=tmp_path, browser_headed=False)
    w = browser.BrowserWorker(s)
    w.start(headed=False)
    monkeypatch.setattr(browser, "get_driver", lambda st, b=None: w)
    db = Database(tmp_path / "t.sqlite3")
    try:
        t0 = time.time()
        w.open(base + "/")
        snap = run_tool(db, s, "browser_snapshot", {})
        assert snap["ok"], snap
        line = next(ln for ln in snap["text"].splitlines()
                    if '"Search"' in ln and "input" in ln)
        n = int(line.split("]")[0].lstrip("["))
        r = run_tool(db, s, "browser_fill",
                     {"ref": n, "snapshot_id": snap["snapshot_id"],
                      "value": "ora dot", "press_enter": True})
        assert r["ok"], r
        assert r["title"] == "Results for ora dot"
        assert "Top result for ora dot" in r["text"]
        assert time.time() - t0 < 30
        # the old number is now stale (the page moved on)
        again = run_tool(db, s, "browser_click",
                         {"ref": n, "snapshot_id": snap["snapshot_id"]})
        assert again["ok"] is False and "browser_snapshot" in again["error"]
    finally:
        w.stop()
        srv.shutdown()
