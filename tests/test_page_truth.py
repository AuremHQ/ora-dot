"""Phase 6: page truth - new tabs followed, SPA load waited for, dialogs
handled, and no 'I read the page' claim on an empty page."""
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser, claim_guard, gates, page_truth, skills
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool


# --- unit: empty page ---------------------------------------------------
@pytest.mark.parametrize("text,empty", [
    ("", True), (None, True), ("   \n\t ", True), ("loading...", True),
    ("x" * 39, True), ("A real page with enough words on it to be read, ok.", False),
    ("日本語のページです。十分な長さのテキストがここにあります。これは本物のページです。", False),
])
def test_is_empty_page(text, empty):
    assert page_truth.is_empty_page(text) is empty


# --- unit: which tab is "the page" ---------------------------------------
class P:
    def __init__(self, closed=False):
        self.closed = closed

    def is_closed(self):
        return self.closed


def test_pick_page_keeps_current_when_nothing_new():
    a = P()
    assert page_truth.pick_page([a], a, {id(a)}) is a


def test_pick_page_follows_a_new_tab():
    a, b = P(), P()
    assert page_truth.pick_page([a, b], a, {id(a)}) is b


def test_pick_page_falls_back_when_current_closed():
    a, b = P(closed=True), P()
    assert page_truth.pick_page([a, b], a, {id(a), id(b)}) is b


def test_pick_page_ignores_closed_new_tabs_and_handles_none_open():
    a, b = P(), P(closed=True)
    assert page_truth.pick_page([a, b], a, {id(a)}) is a
    assert page_truth.pick_page([], a, {id(a)}) is None
    assert page_truth.pick_page([P(closed=True)], None, set()) is None


# --- unit: dialogs -------------------------------------------------------
@pytest.mark.parametrize("kind,action", [
    ("alert", "accept"), ("confirm", "dismiss"), ("prompt", "dismiss"),
    ("beforeunload", "dismiss"), ("print", "dismiss"), ("weird", "dismiss"),
])
def test_dialog_policy_never_says_yes_to_a_question(kind, action):
    assert page_truth.dialog_action(kind) == action


def test_dialog_note_is_short_and_honest():
    n = page_truth.dialog_note("confirm", "Delete everything?" + "x" * 500)
    assert n["type"] == "confirm" and n["handled"] == "dismissed"
    assert len(n["message"]) <= 200


# --- claim guard: no "I read it" on an empty page --------------------------
def _act(tool, result, **args):
    return {"tool": tool, "args": args, "result": result}


def test_read_claim_on_empty_page_is_not_kept():
    actions = [_act("browser_open", {"ok": True, "url": "https://a.test/",
                                     "title": "App", "text": "", "empty": True},
                    url="https://a.test/")]
    out, claims = claim_guard.verify_reply(
        "I read the page and it lists three plans.", actions)
    assert "three plans" not in out
    assert "empty" in out.lower()
    assert claims[0]["outcome"] == "rewritten"


def test_read_claim_on_a_real_page_is_kept():
    actions = [_act("browser_read", {"ok": True, "url": "https://a.test/",
                                     "text": "Plans: Free, Pro, Team. " * 5})]
    out, claims = claim_guard.verify_reply("I read the page: it has three plans.", actions)
    assert claims[0]["outcome"] == "kept" and "three plans" in out


def test_one_good_read_backs_the_claim_even_after_an_empty_one():
    actions = [
        _act("browser_open", {"ok": True, "text": "", "empty": True}, url="https://a.test/"),
        _act("browser_read", {"ok": True, "text": "Real content here. " * 6}),
    ]
    _out, claims = claim_guard.verify_reply("I read the page.", actions)
    assert claims[0]["outcome"] == "kept"


# --- tool: browser_wait --------------------------------------------------
def test_browser_wait_is_a_registered_read_tool():
    assert "browser_wait" in {t["function"]["name"] for t in TOOL_SCHEMAS}
    assert "browser_wait" in gates.READ_TOOLS
    assert "browser_wait" in skills.KNOWN_TOOLS


def test_browser_wait_clamps_and_validates(tmp_path, monkeypatch):
    seen = {}

    class D:
        def wait_for(self, selector, timeout_s):
            seen.update(selector=selector, timeout_s=timeout_s)
            return {"ok": True, "found": True, "url": "u", "title": "t"}

    monkeypatch.setattr(browser, "get_driver", lambda s, b=None: D())
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    run_tool(db, s, "browser_wait", {"selector": "#x", "timeout_s": 9999})
    assert seen["timeout_s"] <= 15
    run_tool(db, s, "browser_wait", {"selector": "#x", "timeout_s": -4})
    assert seen["timeout_s"] >= 1
    run_tool(db, s, "browser_wait", {"selector": "#x", "timeout_s": "abc"})
    assert 1 <= seen["timeout_s"] <= 15


# --- live (opt-in): a real Chromium ----------------------------------------
LIVE = os.environ.get("ORA_DOT_BROWSER_SMOKE") == "1"

PAGES = {
    "/": ("<title>Home</title><body><a id=nt href='/second' target=_blank>"
          "open second</a><button id=al onclick=\"alert('hi')\">alert</button>"
          "<button id=cf onclick=\"document.title=confirm('Delete all?')?'YES':'NO'\">"
          "confirm</button>"
          "<p>This home page has enough real words on it to count as readable text.</p>"),
    "/second": "<title>Second tab</title><body><p>Second tab body with plenty of real readable words in it.</p>",
    "/spa": ("<title>SPA</title><body><div id=root></div><script>"
             "setTimeout(()=>{document.getElementById('root').innerHTML="
             "'<h1>Loaded app</h1><p>The app finished rendering its content here.</p>'},900)</script>"),
    "/blank": "<title>Blank SPA</title><body><div id=root></div>",
    "/late": ("<title>Late</title><body><div id=box></div><script>"
              "setTimeout(()=>{document.getElementById('box').innerHTML='<b id=ready>ok</b>'},700)</script>"
              "<p>Some words so the page itself is not empty at all, for sure.</p>"),
    "/popper": ("<title>Popper</title><body><p>Page that opens a tab later on its own, "
                "like a user would.</p><script>setTimeout(()=>window.open('/second'),300)</script>"),
}


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0], PAGES["/"])
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<html>{body}</body></html>".encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def live(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    s = Settings(data_dir=tmp_path, workdir=tmp_path, browser_headed=False)
    w = browser.BrowserWorker(s)
    w.start(headed=False)
    yield w, f"http://127.0.0.1:{srv.server_address[1]}"
    w.stop()
    srv.shutdown()


skip_live = pytest.mark.skipif(not LIVE, reason="set ORA_DOT_BROWSER_SMOKE=1")


@skip_live
def test_live_click_on_target_blank_follows_the_new_tab(live):
    w, base = live
    w.open(base + "/")
    r = w.click("#nt")
    assert r["ok"] and r["title"] == "Second tab"
    assert r["url"].endswith("/second") and r["new_tab"] is True
    assert "Second tab body" in r["text"]
    assert w.read()["title"] == "Second tab"  # later reads stay on it


@skip_live
def test_live_a_tab_the_user_opens_is_picked_up_on_next_read(live):
    w, base = live
    w.open(base + "/popper")
    import time
    time.sleep(1.2)
    r = w.read()
    assert r["title"] == "Second tab" and r["new_tab"] is True


@skip_live
def test_live_alert_is_accepted_and_reported(live):
    w, base = live
    w.open(base + "/")
    r = w.click("#al")
    assert r["ok"]
    assert r["dialogs"] == [{"type": "alert", "message": "hi", "handled": "accepted"}]
    assert w.read().get("dialogs") in (None, [])  # reported once


@skip_live
def test_live_confirm_is_dismissed_never_accepted(live):
    w, base = live
    w.open(base + "/")
    r = w.click("#cf")
    assert r["dialogs"][0]["type"] == "confirm" and r["dialogs"][0]["handled"] == "dismissed"
    assert w.read()["title"] == "NO"  # the page saw "Cancel"


@skip_live
def test_live_spa_that_renders_late_is_waited_for(live):
    w, base = live
    r = w.open(base + "/spa")
    assert "Loaded app" in r["text"] and r["empty"] is False


@skip_live
def test_live_truly_empty_spa_is_flagged_empty(live):
    w, base = live
    r = w.open(base + "/blank")
    assert r["empty"] is True and r["ok"] is True


@skip_live
def test_live_wait_for_selector_found_and_timeout(live):
    w, base = live
    w.open(base + "/late")
    ok = w.wait_for("#ready", 5)
    assert ok["ok"] and ok["found"] is True
    w.open(base + "/late")
    miss = w.wait_for("#never", 1)
    assert miss["ok"] is True and miss["found"] is False
