"""Chat browser run: deterministic first navigation + progress shape.

Video evidence (Dec 13): chat "search on github a repo name spg
hospitality" -> Run #11 Running Turn 0 stuck, browser on about:blank,
never navigates. Root cause: drive_run went straight to the model
loop; if the model emitted no browser_open tool call, nothing ever
navigated. These tests pin: (b) first action navigates to a
deterministically derived target, about:blank is never a working
state, nav failure = error + retryable; (c) run object exposes
turn/current_url/progress/error for the chat card.
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser_agent
from ora_dot.config import Settings
from ora_dot.database import Database


@pytest.fixture()
def db(tmp_path):
    return Database(tmp_path / "test.db")


@pytest.fixture()
def settings(tmp_path):
    return Settings(data_dir=tmp_path, workdir=tmp_path)


# --- derive_start_url ---------------------------------------------------

def test_github_repo_search_from_video_task():
    assert browser_agent.derive_start_url(
        "search on github a repo name spg hospitality") == (
        "https://github.com/search?q=spg+hospitality&type=repositories")


def test_github_search_for_query():
    assert browser_agent.derive_start_url(
        "search github for ora dot") == (
        "https://github.com/search?q=ora+dot&type=repositories")


def test_github_create_repo_goes_to_new():
    assert browser_agent.derive_start_url(
        "create a new repo on github named spg") == "https://github.com/new"


def test_explicit_url_wins():
    assert browser_agent.derive_start_url(
        "open https://example.com/invoices and list them") == (
        "https://example.com/invoices")


def test_bare_domain():
    assert browser_agent.derive_start_url(
        "go to example.com/pricing and read it") == (
        "https://example.com/pricing")


def test_plain_search_starts_at_the_search_box():
    # Phase 11 spec change: no pre-built results URL; the agent types the
    # query into the search box and presses Enter (see test_router_11).
    url = browser_agent.derive_start_url("search for best chai in brampton")
    assert url == "https://duckduckgo.com/"


def test_no_derivable_target_returns_none():
    assert browser_agent.derive_start_url(
        "log in to my bank and check my balance") is None


# --- run object shape ----------------------------------------------------

def test_run_object_exposes_progress_fields(db):
    run = browser_agent.create_run(
        db, "search on github a repo name spg hospitality")
    assert run["start_url"] == (
        "https://github.com/search?q=spg+hospitality&type=repositories")
    assert run["current_url"] is None  # never about:blank
    assert run["turn"] == 0
    assert run["progress"]["status"] == "running"
    assert "github.com" in run["progress"]["message"]
    assert run["error"] == ""
    assert run["retryable"] is False
    assert "screenshot_url" in run


# --- drive_run: first action navigates -----------------------------------

def _fake_model(calls, reply="done"):
    async def fake_run_chat(db_, settings_, adapter, message, **kwargs):
        calls.append(("model", message))
        return {"conversation_id": "c1", "actions": [],
                "pending_approvals": [], "status": "ok",
                "reply": reply, "structured": {"summary": reply}}
    return fake_run_chat


def test_first_action_navigates_before_model(db, settings, monkeypatch):
    calls = []

    def fake_open(db_, settings_, url):
        calls.append(("open", url))
        return {"ok": True, "url": url, "title": "Search",
                "text": "results", "wall": None}

    monkeypatch.setattr(browser_agent.browser, "open_page", fake_open)
    monkeypatch.setattr(browser_agent, "run_chat_async",
                        _fake_model(calls))
    task = "search on github a repo name spg hospitality"
    run = browser_agent.create_run(db, task)
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter=None, run_id=run["id"],
        first_message=task))
    assert calls[0] == (
        "open",
        "https://github.com/search?q=spg+hospitality&type=repositories")
    assert calls[1][0] == "model"
    assert "already open" in calls[1][1]
    assert out["status"] == "done"
    assert out["steps"][0]["tool"] == "browser_open"
    assert out["steps"][0]["ok"] is True
    assert out["current_url"].startswith("https://github.com/search")
    assert out["turn"] >= 1


def test_nav_failure_is_error_and_retryable(db, settings, monkeypatch):
    calls = []

    def fake_open(db_, settings_, url):
        calls.append(("open", url))
        return {"ok": False, "error": "net::ERR_NAME_NOT_RESOLVED"}

    monkeypatch.setattr(browser_agent.browser, "open_page", fake_open)
    monkeypatch.setattr(browser_agent, "run_chat_async",
                        _fake_model(calls))
    task = "search on github a repo name spg hospitality"
    run = browser_agent.create_run(db, task)
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter=None, run_id=run["id"],
        first_message=task))
    assert out["status"] == "failed"
    assert "ERR_NAME_NOT_RESOLVED" in out["error"]
    assert out["retryable"] is True
    assert out["current_url"] is None
    # Model never ran against a blank page.
    assert [c[0] for c in calls] == ["open"]


def test_about_blank_result_is_failure_not_working(db, settings,
                                                   monkeypatch):
    def fake_open(db_, settings_, url):
        return {"ok": True, "url": "about:blank", "title": "",
                "text": "", "wall": None}

    monkeypatch.setattr(browser_agent.browser, "open_page", fake_open)
    monkeypatch.setattr(browser_agent, "run_chat_async",
                        _fake_model([]))
    task = "open https://example.com and read it"
    run = browser_agent.create_run(db, task)
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter=None, run_id=run["id"],
        first_message=task))
    assert out["status"] == "failed"
    assert out["retryable"] is True
    assert out["current_url"] is None


def test_no_derivable_target_still_runs_model(db, settings, monkeypatch):
    calls = []
    monkeypatch.setattr(
        browser_agent.browser, "open_page",
        lambda *a: (_ for _ in ()).throw(AssertionError("no nav")))
    monkeypatch.setattr(browser_agent, "run_chat_async",
                        _fake_model(calls))
    task = "log in to my bank and check my balance"
    run = browser_agent.create_run(db, task)
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter=None, run_id=run["id"],
        first_message=task))
    assert out["status"] == "done"
    assert calls and calls[0][0] == "model"


# --- worker start: no duplicate about:blank tabs -------------------------

def test_worker_reuses_restored_page_and_closes_extra_blanks():
    from ora_dot.browser_worker import _initial_page

    class FakePage:
        def __init__(self, url):
            self.url = url
            self.closed = False

        def close(self):
            self.closed = True

    restored, blank = FakePage("about:blank"), FakePage("about:blank")

    class FakeContext:
        def __init__(self):
            self.pages = [restored, blank]

        def new_page(self):
            raise AssertionError("must not add another blank tab")

    page = _initial_page(FakeContext())
    assert page is restored
    assert blank.closed is True


def test_ensure_headed_restart_restores_open_page(monkeypatch, settings):
    from ora_dot import browser

    class FakeWorker:
        def __init__(self):
            self.running = True
            self.headed = False
            self.opened = []

        def status(self):
            return {"ok": True, "running": True,
                    "url": "https://github.com/search?q=spg",
                    "title": "Search", "headed": self.headed}

        def start(self, headed=None):
            self.headed = bool(headed)

        def open(self, url):
            self.opened.append(url)
            return {"ok": True, "url": url, "title": "Search"}

    fake = FakeWorker()
    monkeypatch.setattr(browser, "_WORKER", fake)
    out = browser.ensure_headed(settings, True)
    assert out["ok"] is True
    assert out["restarted"] is True
    assert fake.opened == ["https://github.com/search?q=spg"]
    assert "lost" not in out["note"]


# --- start-from-chat API: create + start in one call ---------------------

def test_from_chat_creates_and_starts_in_one_call(db, settings,
                                                  monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from ora_dot import api as api_module
    from ora_dot.runs import RunRegistry

    driven = []

    async def fake_drive(db_, settings_, adapter, run_id, message,
                         chat_run=None, bot_id=None):
        driven.append((run_id, message))
        return browser_agent.get_run(db_, run_id)

    monkeypatch.setattr(browser_agent, "drive_run", fake_drive)
    app = FastAPI()
    app.include_router(api_module.browser_agent_router)
    app.state.db = db
    app.state.settings = settings
    app.state.adapter = None
    app.state.runs = RunRegistry()
    with TestClient(app) as client:
        resp = client.post("/api/browser-agent/from-chat", json={
            "task": "search on github a repo name spg hospitality",
            "conversation_id": "conv-1"})
        assert resp.status_code == 202
        run = resp.json()
        assert run["conversation_id"] == "conv-1"
        assert run["start_url"] == (
            "https://github.com/search?q=spg+hospitality"
            "&type=repositories")
        assert run["current_url"] is None
        assert run["progress"]["status"] == "running"
        # Polling shape for the chat card.
        polled = client.get(f"/api/browser-agent/runs/{run['id']}")
        assert polled.status_code == 200
        body = polled.json()
        for key in ("id", "status", "turn", "current_url", "progress",
                    "error", "retryable", "screenshot_url", "steps"):
            assert key in body
        # Retry refuses a still-running run.
        retry = client.post(f"/api/browser-agent/runs/{run['id']}/retry")
        assert retry.status_code == 400
    assert driven and driven[0][0] == run["id"]


def test_retry_failed_run_starts_new_run(db, settings, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from ora_dot import api as api_module
    from ora_dot.runs import RunRegistry

    async def fake_drive(db_, settings_, adapter, run_id, message,
                         chat_run=None, bot_id=None):
        return browser_agent.get_run(db_, run_id)

    monkeypatch.setattr(browser_agent, "drive_run", fake_drive)
    old = browser_agent.create_run(
        db, "search on github a repo name spg hospitality")
    browser_agent._finish(db, old["id"], "failed", "Could not open …")
    app = FastAPI()
    app.include_router(api_module.browser_agent_router)
    app.state.db = db
    app.state.settings = settings
    app.state.adapter = None
    app.state.runs = RunRegistry()
    with TestClient(app) as client:
        resp = client.post(f"/api/browser-agent/runs/{old['id']}/retry")
        assert resp.status_code == 202
        new = resp.json()
        assert new["id"] != old["id"]
        assert new["task"] == old["task"]
        assert new["status"] == "running"
