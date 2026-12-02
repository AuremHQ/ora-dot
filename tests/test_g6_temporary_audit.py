"""G6 regression tests — temporary (incognito) chats must leave NO audit trace.

Root cause (Dec 1, PC evidence): during the T8 16384 probe round the audit
count rose 6104→6125 although all 3 probes were temporary:true. The 21 rows
were tool/browser rows from the probes' web_search + browser_open +
browser_read calls: tools.run_tool audits every tool call and browser._audit
audits every browser action, with no persist/audit flag. The agent-level
skill/reply rows were correctly guarded — the leak is at the tool layer.
Each test below asserts count_events() does not move for a temporary turn
on one of the leak paths.
"""

import socket
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, browser
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


class ToolAdapter:
    """First call: one read_file tool call. Second call: the answer."""

    def __init__(self, filename):
        self.calls = 0
        self.filename = filename

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "read_file",
                                  "arguments": {"path": self.filename}}}
                ],
            }
        return {"role": "assistant", "content": "The file says tool-ran-ok."}


class BrowserAdapter:
    """First call: one browser_open tool call. Second call: the answer."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "browser_open",
                                  "arguments": {"url": "https://example.com/"}}}
                ],
            }
        return {"role": "assistant", "content": "The page is Example Domain."}


class SlowAdapter:
    """Blocks in chat() so a Stop can land mid-generation."""

    def chat(self, messages, tools=None, model=None):
        time.sleep(10)
        return {"role": "assistant", "content": "too late"}


class FakeWorker:
    """Stands in for BrowserWorker: records calls, returns canned pages.
    Copied from tests/test_browser.py — running must start True and
    start()/stop() must exist, because browser.get_worker() calls
    start() whenever running is False."""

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


def _fake_public_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


@pytest.fixture
def fake_worker(monkeypatch):
    fake = FakeWorker()
    monkeypatch.setattr(browser, "_WORKER", fake)
    return fake


@pytest.fixture
def public_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)


def _client(tmp_path, adapter):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    db = Database(tmp_path / "test.sqlite3")
    app.state.db = db
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    app.state.adapter = adapter
    return TestClient(app)  # use as `with _client(...) as client:` so the
    # portal stays alive and the background run task is not cancelled
    # between requests (tests/test_stop.py uses the same form)


def _wait_for(client, run_id, statuses, timeout=15.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/chat/runs/{run_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in statuses:
            return last
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} never reached {statuses}; last: {last}")


def _wait_for_stage(client, run_id, stage, timeout=10.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/chat/runs/{run_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last.get("stage") == stage:
            return last
        time.sleep(0.002)
    raise AssertionError(
        f"run {run_id} never reached stage {stage}; last: {last}")


# --- G6 main leak: tool calls inside a temporary turn ----------------------


def test_g6_temporary_turn_with_tool_calls_writes_no_audit_rows(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    (tmp_path / "note.txt").write_text("tool-ran-ok", encoding="utf-8")
    before = audit.count_events(db)
    result = agent.run_chat(db, settings, ToolAdapter("note.txt"),
                            "read the note and tell me", persist=False)
    assert "tool-ran-ok" in result["reply"]
    assert result["conversation_id"].startswith("tmp-")
    assert len(result["actions"]) == 1
    assert result["actions"][0]["tool"] == "read_file"
    assert audit.count_events(db) == before


def test_g6_temporary_turn_with_browser_tool_writes_no_audit_rows(
        tmp_path, fake_worker, public_dns):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    before = audit.count_events(db)
    result = agent.run_chat(db, settings, BrowserAdapter(),
                            "open example.com and tell me", persist=False)
    assert result["conversation_id"].startswith("tmp-")
    assert len(result["actions"]) == 1
    assert result["actions"][0]["tool"] == "browser_open"
    assert fake_worker.calls == [("open", "https://example.com/")]
    assert audit.count_events(db) == before


def test_g6_run_tool_audit_events_false_writes_no_rows(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    (tmp_path / "note.txt").write_text("tool-ran-ok", encoding="utf-8")
    before = audit.count_events(db)
    r = run_tool(db, settings, "read_file", {"path": "note.txt"},
                 audit_events=False)
    assert r["ok"] is True
    assert audit.count_events(db) == before
    # Control: the default still audits (and proves no suppression leaked
    # from the audit_events=False call into the next call).
    r = run_tool(db, settings, "read_file", {"path": "note.txt"})
    assert r["ok"] is True
    assert audit.count_events(db) == before + 1


# --- Same-class unguarded paths -------------------------------------------


def test_g6_temporary_too_long_message_writes_no_audit_rows(tmp_path):
    # NOTE: the client MUST be used as a context manager (with ... as
    # client:) — a bare TestClient tears its portal down between
    # requests and cancels the background run task (see the cancel
    # test below; tests/test_stop.py uses the same `with` form).
    with _client(tmp_path, ToolAdapter("note.txt")) as client:
        db = client.app.state.db
        before = audit.count_events(db)
        long_message = "word " * 25000  # ~31k estimated tokens, window 8192
        r = client.post("/api/chat",
                        json={"message": long_message, "temporary": True})
        assert r.status_code == 202, r.text
        final = _wait_for(client, r.json()["run_id"],
                          ("done", "error", "cancelled"))
        # Count FIRST: the leak is the assertion that matters. (On the
        # unfixed code the run ends in "error", not "done": the
        # unguarded save_message in the too-long branch raises a
        # FOREIGN KEY violation — no conversation row exists for a
        # tmp- id — and the generic handler writes a SECOND audit row.
        # So RED fails here with 2 == 0; after the fix the run
        # completes as done/failed and every assertion below passes.)
        assert audit.count_events(db) == before
        assert final["status"] == "done", final
        assert final["result"]["status"] == "failed"
        assert final["result"]["failure"]["kind"] == "message_too_long"
        assert db.query("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
        assert db.query("SELECT COUNT(*) AS n FROM conversations")[0]["n"] == 0


def test_g6_temporary_cancelled_run_writes_no_audit_rows(tmp_path):
    with _client(tmp_path, SlowAdapter()) as client:
        db = client.app.state.db
        before = audit.count_events(db)
        r = client.post("/api/chat",
                        json={"message": "take your time", "temporary": True})
        assert r.status_code == 202, r.text
        run_id = r.json()["run_id"]
        _wait_for_stage(client, run_id, "generating")
        stop = client.post(f"/api/chat/runs/{run_id}/stop")
        assert stop.status_code == 200, stop.text
        assert stop.json()["stopped"] is True
        final = _wait_for(client, run_id, ("cancelled", "done", "error"))
        assert final["status"] == "cancelled", final
        assert audit.count_events(db) == before


def test_g6_temporary_errored_run_writes_no_audit_rows(tmp_path, monkeypatch):
    async def _boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(agent, "run_chat_async", _boom)
    with _client(tmp_path, ToolAdapter("note.txt")) as client:
        db = client.app.state.db
        before = audit.count_events(db)
        r = client.post("/api/chat",
                        json={"message": "anything", "temporary": True})
        assert r.status_code == 202, r.text
        final = _wait_for(client, r.json()["run_id"],
                          ("error", "done", "cancelled"))
        assert final["status"] == "error", final
        assert audit.count_events(db) == before
