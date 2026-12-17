"""G5+G11: browser-agent stuck/slow honesty + handoff verification.

A run whose model turn hangs must not sit in 'running' forever with a
spinner: each turn has a timeout, the public run shape carries
elapsed/last-activity/stuck, steps carry timestamps, and a 'done'
with no successful browser step is labelled unverified (status
contract unchanged).
"""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser_agent
from ora_dot.config import Settings
from ora_dot.database import Database


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def test_fresh_run_not_stuck_and_carries_elapsed(tmp_path):
    db, _ = _setup(tmp_path)
    run = browser_agent.create_run(db, "log in to my bank")
    assert run["stuck"] is False
    assert run["elapsed_seconds"] >= 0
    assert run["last_activity_at"]


def test_old_running_run_is_stuck_with_honest_message(tmp_path):
    db, _ = _setup(tmp_path)
    run = browser_agent.create_run(db, "log in to my bank")
    old = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    db.execute("UPDATE browser_agent_runs SET created_at = ? WHERE id = ?",
               (old, run["id"]))
    out = browser_agent.get_run(db, run["id"])
    assert out["stuck"] is True
    assert out["elapsed_seconds"] >= 590
    assert "slow" in out["progress"]["message"].lower() \
        or "stuck" in out["progress"]["message"].lower()


def test_steps_carry_timestamp_and_refresh_activity(tmp_path):
    db, _ = _setup(tmp_path)
    run = browser_agent.create_run(db, "log in to my bank")
    old = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    db.execute("UPDATE browser_agent_runs SET created_at = ? WHERE id = ?",
               (old, run["id"]))
    browser_agent._append_steps(db, run["id"], [{
        "tool": "browser_read", "args": {},
        "result": {"ok": True, "url": "https://example.com"}}])
    out = browser_agent.get_run(db, run["id"])
    assert out["steps"][0]["at"]
    assert out["stuck"] is False  # fresh step = activity


def test_hung_model_turn_times_out_instead_of_running_forever(
        tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)

    async def hang(*a, **k):
        await asyncio.sleep(30)

    monkeypatch.setattr(browser_agent, "run_chat_async", hang)
    monkeypatch.setattr(browser_agent, "TURN_TIMEOUT_SECONDS", 0.2)
    task = "log in to my bank and check my balance"
    run = browser_agent.create_run(db, task)
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter=None, run_id=run["id"],
        first_message=task))
    assert out["status"] == "failed"
    assert "timed out" in out["error"].lower()
    assert out["retryable"] is True


def test_done_without_successful_step_is_labelled_unverified(
        tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)

    async def fake(*a, **k):
        return {"conversation_id": "c1", "actions": [],
                "pending_approvals": [], "status": "ok",
                "reply": "done", "structured": {"summary": "done"}}

    monkeypatch.setattr(browser_agent, "run_chat_async", fake)
    task = "log in to my bank and check my balance"
    run = browser_agent.create_run(db, task)
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter=None, run_id=run["id"],
        first_message=task))
    assert out["status"] == "done"  # contract unchanged
    assert out["verified"] is False
    assert any("unverified" in o.lower() for o in out["outstanding"])
