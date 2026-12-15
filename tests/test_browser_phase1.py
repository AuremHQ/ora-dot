"""Web-flow Phase 1 (Dec 15 2026): the prompt tells the truth, chat gets
its hands, fill can press Enter, replies show the page, the window
comes to the front.

Why: the prompts said the browser was "hidden" while the tool
descriptions (and the code) say it opens a visible window, so the
model picked "hidden" and lied to the user. Chat had no click / fill /
download / screenshot tools at all, so a search could not even be
typed. These tests pin the fix.
"""
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ora_dot import browser, browser_worker, skills, tools
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.house_rules import HOUSE_RULES

BAD = re.compile(r"\b(hidden|invisible)\b|peeche|can'?t see it in this chat",
                 re.IGNORECASE)
CHAT_BROWSER_TOOLS = ["browser_click", "browser_fill", "browser_download",
                      "browser_screenshot", "browser_close"]


# -- 1. no "hidden / invisible browser" anywhere the model reads ---------

def test_house_rules_do_not_call_the_browser_hidden():
    assert not BAD.search(HOUSE_RULES), BAD.search(HOUSE_RULES)
    assert "visible" in HOUSE_RULES.lower()


def test_no_skill_prompt_or_description_calls_the_browser_hidden():
    for f in sorted((ROOT / "backend/ora_dot/skills").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        for key in ("system_prompt", "description"):
            m = BAD.search(d.get(key, ""))
            assert not m, (f.name, key, m.group(0))


def test_no_browser_tool_description_calls_the_browser_hidden():
    for t in tools.TOOL_SCHEMAS:
        fn = t["function"]
        if fn["name"].startswith("browser_"):
            assert not BAD.search(fn["description"]), fn["name"]


def test_browser_skills_say_the_window_is_visible():
    for name in ("general-assistant", "browser-agent", "research-public-web"):
        d = json.loads((ROOT / "backend/ora_dot/skills" / f"{name}.json")
                       .read_text(encoding="utf-8"))
        assert "visible" in d["system_prompt"].lower(), name


# -- 2. chat can click / fill / download / screenshot / close ------------

def test_general_assistant_has_the_browser_hands():
    d = json.loads((ROOT / "backend/ora_dot/skills/general-assistant.json")
                   .read_text(encoding="utf-8"))
    for name in CHAT_BROWSER_TOOLS:
        assert name in d["tools"], name
    # it must no longer tell the model it cannot work in a browser
    assert "you cannot do it from here" not in d["system_prompt"]


def test_general_assistant_still_loads_through_the_skill_validator():
    loaded = skills.load_skills()
    assert "general-assistant" in loaded
    for name in CHAT_BROWSER_TOOLS:
        assert name in loaded["general-assistant"].tools


def test_every_new_chat_tool_has_a_schema_and_a_gate_class():
    from ora_dot import gates
    names = {t["function"]["name"] for t in tools.TOOL_SCHEMAS}
    for name in CHAT_BROWSER_TOOLS:
        assert name in names, name
    # click / fill / download still need approval (not silently read-only)
    for name in ("browser_click", "browser_fill", "browser_download"):
        assert name in gates.MUTATING_TOOLS, name


# -- 3. fill v2: press_enter, and replies that show the page -------------

def _fill_schema():
    return next(t["function"] for t in tools.TOOL_SCHEMAS
                if t["function"]["name"] == "browser_fill")


def test_browser_fill_schema_offers_press_enter():
    props = _fill_schema()["parameters"]["properties"]
    assert props["press_enter"]["type"] == "boolean"
    assert "press_enter" not in _fill_schema()["parameters"].get("required", [])


class StubDriver:
    headed = True
    engine = "chromium"

    def __init__(self):
        self.calls = []

    def fill(self, selector, value, allow_credentials, press_enter=False):
        self.calls.append(("fill", selector, value, allow_credentials, press_enter))
        return {"ok": True, "url": "https://x.test/r", "title": "R",
                "text": "result one"}

    def click(self, selector):
        self.calls.append(("click", selector))
        return {"ok": True, "url": "https://x.test/", "title": "T", "text": "t"}

    def open(self, url):
        return {"ok": True, "url": url, "title": "T", "text": "t"}

    def read(self):
        return {"ok": True, "url": "https://x.test/", "title": "T", "text": "t"}


@pytest.fixture
def stub(tmp_path, monkeypatch):
    d = StubDriver()
    monkeypatch.setattr(browser, "get_driver", lambda settings, bot: d)
    # No DNS in CI sandboxes: the public-URL check is not under test here.
    monkeypatch.setattr(browser, "_validate_public_url", lambda url: None)
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    return d, Database(tmp_path / "t.sqlite3"), s


def test_press_enter_reaches_the_driver(stub):
    d, db, s = stub
    r = tools._browser_fill(db, s, {"selector": "#q", "value": "ora",
                                    "press_enter": True})
    assert r["ok"] is True
    assert d.calls == [("fill", "#q", "ora", False, True)]


def test_press_enter_defaults_to_false(stub):
    d, db, s = stub
    tools._browser_fill(db, s, {"selector": "#q", "value": "ora"})
    assert d.calls[0][-1] is False


@pytest.mark.parametrize("junk", ["yes", 1, None, [], {"a": 1}])
def test_press_enter_junk_values_do_not_press(stub, junk):
    d, db, s = stub
    tools._browser_fill(db, s, {"selector": "#q", "value": "v",
                                "press_enter": junk})
    assert d.calls[0][-1] is (junk is True)


def test_every_browser_reply_says_whether_the_window_is_visible(stub):
    d, db, s = stub
    for call in (lambda: browser.open_page(db, s, "https://example.com"),
                 lambda: browser.read_page(db, s),
                 lambda: browser.click_element(db, s, "#go"),
                 lambda: browser.fill_field(db, s, "#q", "v")):
        r = call()
        assert r["visible"] is True, r
    d.headed = False
    assert browser.read_page(db, s)["visible"] is False


# -- 4. the window comes to the front on EVERY action, errors surface ----

class FakePage:
    def __init__(self, boom=False):
        self.fronted = 0
        self.boom = boom

    def bring_to_front(self):
        if self.boom:
            raise RuntimeError("no window")
        self.fronted += 1


def test_front_is_called_when_headed():
    p = FakePage()
    browser_worker._front(p, headed=True)
    assert p.fronted == 1


def test_front_is_skipped_when_headless():
    p = FakePage()
    browser_worker._front(p, headed=False)
    assert p.fronted == 0


def test_front_failure_is_not_swallowed():
    with pytest.raises(RuntimeError, match="no window"):
        browser_worker._front(FakePage(boom=True), headed=True)
