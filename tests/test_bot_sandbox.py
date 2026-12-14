"""Phase 5: per-bot computer/sandbox — isolated browser per bot.

No real browser is launched: workers/drivers are fakes injected into
the registry. What is pinned here is the isolation contract — paths,
routing, close/delete scope, and that the old guards still apply
inside a bot's sandbox.
"""

import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser, gates
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


class FakeWorker:
    def __init__(self, settings, bot_id="main"):
        self.settings = settings
        self.bot_id = bot_id
        self.calls = []
        self.running = True
        self.stopped = False
        self.headed = False

    def start(self, headed=None):
        self.running = True
        if headed is not None:
            self.headed = bool(headed)

    def stop(self):
        self.stopped = True
        self.running = False

    def open(self, url):
        self.calls.append(("open", url))
        return {"ok": True, "title": f"{self.bot_id} page", "url": url,
                "text": f"seen by {self.bot_id}"}

    def read(self):
        self.calls.append(("read",))
        return {"ok": True, "title": f"{self.bot_id} page",
                "url": "https://example.com/", "text": self.bot_id}

    def click(self, selector):
        self.calls.append(("click", selector))
        return {"ok": True, "url": "https://example.com/next"}

    def fill(self, selector, value, allow_credentials):
        self.calls.append(("fill", selector, allow_credentials))
        return {"ok": True, "url": "https://example.com/form"}

    def describe(self, selector):
        self.calls.append(("describe", selector))
        return {"ok": True, "element": {"tag": "A", "text": "Next",
                                        "aria_label": "", "href": "/n"},
                "url": "https://example.com/", "title": self.bot_id}

    def download(self, url, downloads_dir):
        self.calls.append(("download", url, str(downloads_dir)))
        target = Path(downloads_dir) / "file.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.bot_id.encode())
        return {"ok": True, "path": str(target), "filename": "file.txt",
                "bytes": len(self.bot_id)}

    def screenshot(self):
        self.calls.append(("screenshot",))
        return {"ok": True, "png_bytes": b"\x89PNG-fake", "bytes": 9,
                "width": 10, "height": 10,
                "url": "https://example.com/", "title": self.bot_id}

    def status(self):
        return {"ok": True, "running": self.running,
                "url": "https://example.com/", "title": self.bot_id,
                "headed": self.headed}


@pytest.fixture
def fake_workers(monkeypatch):
    """Registry of fakes, created lazily per bot like the real one."""
    made = {}

    def factory(settings, bot_id="main"):
        worker = FakeWorker(settings, bot_id)
        made[bot_id] = worker
        return worker

    monkeypatch.setattr(browser, "BrowserWorker", factory)
    monkeypatch.setattr(browser, "_WORKERS", {})
    monkeypatch.setattr(browser, "_WORKER", None)
    return made


@pytest.fixture
def public_dns(monkeypatch):
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "",
             ("93.184.215.14", 0))])


# --- paths ---------------------------------------------------------------

def test_main_bot_keeps_legacy_paths(tmp_path):
    _, settings = _setup(tmp_path)
    assert browser.bot_profile_dir(settings, "main") == \
        tmp_path / "browser-profile"
    assert browser.bot_downloads_dir(settings, "main") == \
        tmp_path / "downloads"
    assert browser.bot_profile_dir(settings, None) == \
        tmp_path / "browser-profile"


def test_each_bot_gets_its_own_paths(tmp_path):
    _, settings = _setup(tmp_path)
    coder = browser.bot_profile_dir(settings, "coder")
    research = browser.bot_profile_dir(settings, "researcher")
    assert coder != research
    assert coder != browser.bot_profile_dir(settings, "main")
    assert browser.bot_downloads_dir(settings, "coder") != \
        browser.bot_downloads_dir(settings, "researcher")
    for path in (coder, research,
                 browser.bot_downloads_dir(settings, "coder")):
        assert path.resolve().is_relative_to(tmp_path.resolve())


def test_hostile_bot_id_cannot_escape_data_dir(tmp_path):
    _, settings = _setup(tmp_path)
    for evil in ("../../etc", "..\\..\\win", "/abs/path", "a/b", ".."):
        profile = browser.bot_profile_dir(settings, evil)
        downloads = browser.bot_downloads_dir(settings, evil)
        assert profile.resolve().is_relative_to(tmp_path.resolve())
        assert downloads.resolve().is_relative_to(tmp_path.resolve())
        assert profile != browser.bot_profile_dir(settings, "main")


# --- routing through run_tool ---------------------------------------------

def test_browser_tools_route_to_the_gate_bot(tmp_path, fake_workers,
                                              public_dns):
    db, settings = _setup(tmp_path)
    gate = gates.Gate.chat(bot_id="coder")
    r = run_tool(db, settings, "browser_open",
                 {"url": "https://example.com/"}, gate=gate)
    assert r["ok"] is True
    assert r["bot_id"] == "coder"
    assert "seen by coder" in r["text"]
    assert set(fake_workers) == {"coder"}

    gate2 = gates.Gate.chat(bot_id="researcher")
    r2 = run_tool(db, settings, "browser_open",
                  {"url": "https://example.com/"}, gate=gate2)
    assert r2["bot_id"] == "researcher"
    assert fake_workers["coder"].calls == [("open", "https://example.com/")]
    assert fake_workers["researcher"].calls == \
        [("open", "https://example.com/")]


def test_model_args_cannot_choose_another_bots_browser(
        tmp_path, fake_workers, public_dns):
    db, settings = _setup(tmp_path)
    gate = gates.Gate.chat(bot_id="coder")
    r = run_tool(db, settings, "browser_open",
                 {"url": "https://example.com/", "bot_id": "researcher"},
                 gate=gate)
    assert r["bot_id"] == "coder"
    assert "researcher" not in fake_workers


def test_download_lands_in_that_bots_folder(tmp_path, fake_workers,
                                             public_dns):
    db, settings = _setup(tmp_path)
    gate = gates.Gate(origin="approved", bot_id="coder")
    r = run_tool(db, settings, "browser_download",
                 {"url": "https://example.com/file.txt"}, gate=gate)
    assert r["ok"] is True
    assert r["bot_id"] == "coder"
    landed = Path(r["path"])
    assert landed.read_bytes() == b"coder"
    assert landed.parent == browser.bot_downloads_dir(settings, "coder")
    assert not (tmp_path / "downloads" / "file.txt").exists()


def test_close_closes_only_that_bot(tmp_path, fake_workers, public_dns):
    db, settings = _setup(tmp_path)
    for bot in ("coder", "researcher"):
        run_tool(db, settings, "browser_open",
                 {"url": "https://example.com/"},
                 gate=gates.Gate.chat(bot_id=bot))
    r = run_tool(db, settings, "browser_close", {},
                 gate=gates.Gate(origin="approved", bot_id="coder"))
    assert r["ok"] is True and r["bot_id"] == "coder"
    assert fake_workers["coder"].stopped is True
    assert fake_workers["researcher"].stopped is False
    assert browser.browser_status(settings, bot_id="researcher")["running"]


def test_status_is_per_bot(tmp_path, fake_workers, public_dns):
    db, settings = _setup(tmp_path)
    run_tool(db, settings, "browser_open",
             {"url": "https://example.com/"},
             gate=gates.Gate.chat(bot_id="coder"))
    coder = browser.browser_status(settings, bot_id="coder")
    main = browser.browser_status(settings, bot_id="main")
    assert coder["running"] is True and coder["bot_id"] == "coder"
    assert coder["downloads_dir"] == str(
        browser.bot_downloads_dir(settings, "coder"))
    assert main["running"] is False and main["bot_id"] == "main"


def test_ssrf_guard_still_applies_inside_a_sandbox(tmp_path, fake_workers):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "browser_open",
                 {"url": "http://127.0.0.1:8898/api/health"},
                 gate=gates.Gate.chat(bot_id="coder"))
    assert r["ok"] is False
    assert "coder" not in fake_workers  # never reached a worker


def test_describe_uses_the_gate_bots_page(tmp_path, fake_workers,
                                          public_dns):
    db, settings = _setup(tmp_path)
    run_tool(db, settings, "browser_open",
             {"url": "https://example.com/"},
             gate=gates.Gate.chat(bot_id="coder"))
    with browser.bot_scope("coder"):
        dom = browser.describe_element(settings, "a.next")
    assert dom["title"] == "coder"
    assert ("describe", "a.next") in fake_workers["coder"].calls


# --- approval keeps the bot ------------------------------------------------

def test_approval_executor_resolves_bot_from_conversation(tmp_path):
    from ora_dot.api import _approval_executor, _bot_id_for_conversation

    db, settings = _setup(tmp_path)
    db.execute(
        "INSERT INTO conversations (id, title, bot_id, created_at, "
        "updated_at) VALUES ('c1', 't', 'coder', '2026-01-01', "
        "'2026-01-01')")
    assert _bot_id_for_conversation(db, "c1") == "coder"
    assert _bot_id_for_conversation(db, "missing") == "main"
    assert _bot_id_for_conversation(db, None) == "main"
    executor = _approval_executor(db, settings, "user", bot_id="coder")
    assert executor.bot_id == "coder"


# --- delete sandbox ---------------------------------------------------------

def test_delete_sandbox_removes_only_that_bot(tmp_path, fake_workers,
                                               public_dns):
    db, settings = _setup(tmp_path)
    for bot in ("coder", "researcher"):
        run_tool(db, settings, "browser_open",
                 {"url": "https://example.com/"},
                 gate=gates.Gate.chat(bot_id=bot))
        profile = browser.bot_profile_dir(settings, bot)
        profile.mkdir(parents=True, exist_ok=True)
        (profile / "Cookies").write_text(bot)
    result = browser.delete_bot_sandbox(settings, "coder")
    assert result["ok"] is True
    assert fake_workers["coder"].stopped is True
    assert not browser.bot_profile_dir(settings, "coder").exists()
    assert (browser.bot_profile_dir(settings, "researcher")
            / "Cookies").read_text() == "researcher"


def test_delete_sandbox_refuses_main(tmp_path):
    _, settings = _setup(tmp_path)
    profile = browser.bot_profile_dir(settings, "main")
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_text("main")
    result = browser.delete_bot_sandbox(settings, "main")
    assert result["ok"] is False
    assert (profile / "Cookies").read_text() == "main"


# --- browser-use driver isolation -------------------------------------------

def test_browser_use_paths_and_config_are_per_bot(tmp_path, monkeypatch):
    _, settings = _setup(tmp_path)
    monkeypatch.setattr(browser, "_BU_DRIVERS", {})
    monkeypatch.setattr(browser, "_BU_CONFIGS", {})
    browser.configure_browser_use_driver(
        settings, secrets={"k": "coder-secret"}, bot_id="coder")
    coder = browser.get_browser_use_driver(settings, bot_id="coder")
    research = browser.get_browser_use_driver(settings, bot_id="researcher")
    assert coder is not research
    assert coder.bot_id == "coder"
    assert coder.secrets == {"k": "coder-secret"}
    assert research.secrets == {}
    assert coder.profile_dir != research.profile_dir
    assert coder.workspace_dir != research.workspace_dir
    browser.close_browser_use_driver(bot_id="coder")
    assert "coder" not in browser._BU_DRIVERS
    assert "researcher" in browser._BU_DRIVERS
    browser.close_browser_use_driver()  # all
    assert browser._BU_DRIVERS == {}
