"""Scheduler extras (v2 lane J): weekly / cron / once, natural-language
reminders, morning briefing, drafts-never-publish, Windows wake.

7.2 weekly + cron recurrence, 7.3 fire with the app closed / PC asleep
(Windows Task Scheduler + wake timers), 7.4 morning briefing / digest,
7.5 natural-language reminders, 7.10 scheduled output waits as a
reviewable draft — Dot never publishes or sends on its own.

The Windows registration itself cannot run on this Linux VM: the
tests prove the XML, the trigger mapping and the sync logic with the
PowerShell call mocked, and docs/scheduler-windows-test-plan.md is
the PC checklist. A test that needs a real Windows box says so in
its name.
"""

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient

from ora_dot import agent, gates, reminders, scheduler, tools, windows_scheduler
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.main import create_app
from ora_dot.scheduler_cli import main as cli_main

from tests.test_p0_security import _authed_headers

TORONTO = ZoneInfo("America/Toronto")


def _setup(tmp_path):
    return Database(tmp_path / "t.db"), Settings(
        data_dir=tmp_path, workdir=tmp_path, model="qwen3:8b")


def _at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=TORONTO)


def _row(kind, value, enabled=True, last=None):
    return {"enabled": enabled, "last_run_at": last,
            "schedule_kind": kind, "schedule_value": value}


# --- 7.2 weekly ------------------------------------------------------------

def test_weekly_create_and_due(tmp_path):
    db, _ = _setup(tmp_path)
    bad = scheduler.create_task(
        db, name="x", instruction="do it", schedule_kind="weekly",
        schedule_value="Funday 09:00")
    assert bad["ok"] is False
    assert "Mon 09:00" in bad["error"]
    ok = scheduler.create_task(
        db, name="monday report", instruction="summarise the week",
        schedule_kind="weekly", schedule_value="Mon 09:00")
    assert ok["ok"] is True
    assert ok["task"]["schedule_kind"] == "weekly"
    # 2026-11-23 is a Monday.
    monday = _at(2026, 11, 23, 8, 59)
    assert scheduler.is_due(_row("weekly", "Mon 09:00"), monday) is False
    assert scheduler.is_due(_row("weekly", "Mon 09:00"),
                            _at(2026, 11, 23, 9, 1)) is True
    # Tuesday is not Monday, and Monday already ran today.
    assert scheduler.is_due(_row("weekly", "Mon 09:00"),
                            _at(2026, 11, 24, 9, 1)) is False
    assert scheduler.is_due(
        _row("weekly", "Mon 09:00", last="2026-11-23T09:05:00-05:00"),
        _at(2026, 11, 23, 10, 0)) is False
    # Full day name works too.
    assert scheduler.is_due(_row("weekly", "Monday 09:00"),
                            _at(2026, 11, 23, 9, 1)) is True


# --- 7.2 cron --------------------------------------------------------------

@pytest.mark.parametrize("expr,when,expected", [
    ("0 9 * * 1-5", _at(2026, 11, 27, 9, 0), True),    # Friday 9:00
    ("0 9 * * 1-5", _at(2026, 11, 28, 9, 0), False),   # Saturday 9:00
    ("0 9 * * 1-5", _at(2026, 11, 27, 9, 1), False),   # Friday 9:01
    ("*/15 * * * *", _at(2026, 11, 26, 22, 30), True),
    ("*/15 * * * *", _at(2026, 11, 26, 22, 31), False),
    ("30 8 * * MON-FRI", _at(2026, 11, 27, 8, 30), True),
    ("30 8 * * MON-FRI", _at(2026, 11, 29, 8, 30), False),  # Sunday
    ("0 0 1 * *", _at(2026, 12, 1, 0, 0), True),       # 1st of month
    ("0 0 1 * *", _at(2026, 12, 2, 0, 0), False),
    ("0 12 * * 0", _at(2026, 11, 29, 12, 0), True),    # Sunday noon
    ("0 12 * * 7", _at(2026, 11, 29, 12, 0), True),    # 7 is Sunday too
    ("0 9,17 * * *", _at(2026, 11, 26, 17, 0), True),  # list
    ("0 9,17 * * *", _at(2026, 11, 26, 12, 0), False),
])
def test_cron_matches(expr, when, expected):
    assert scheduler._cron_matches(expr, when) is expected


def test_cron_create_and_due_once_per_minute(tmp_path):
    db, _ = _setup(tmp_path)
    bad = scheduler.create_task(
        db, name="x", instruction="do it", schedule_kind="cron",
        schedule_value="not cron at all")
    assert bad["ok"] is False
    assert "5 fields" in bad["error"]
    ok = scheduler.create_task(
        db, name="weekday nine", instruction="check the inbox",
        schedule_kind="cron", schedule_value="0 9 * * 1-5")
    assert ok["ok"] is True
    row = _row("cron", "0 9 * * 1-5")
    assert scheduler.is_due(row, _at(2026, 11, 27, 9, 0)) is True
    # Already ran in this very minute — no double fire.
    row = _row("cron", "0 9 * * 1-5", last="2026-11-27T09:00:30-05:00")
    assert scheduler.is_due(row, _at(2026, 11, 27, 9, 0)) is False
    # Ran last Friday — due again this Friday.
    row = _row("cron", "0 9 * * 1-5", last="2026-11-20T09:00:00-05:00")
    assert scheduler.is_due(row, _at(2026, 11, 27, 9, 0)) is True


# --- once + local time -----------------------------------------------------

def test_once_runs_exactly_once(tmp_path):
    db, _ = _setup(tmp_path)
    ok = scheduler.create_task(
        db, name="once", instruction="call Alex",
        schedule_kind="once",
        schedule_value="2026-11-27T09:00:00-05:00")
    assert ok["ok"] is True
    row = _row("once", "2026-11-27T09:00:00-05:00")
    assert scheduler.is_due(row, _at(2026, 11, 27, 8, 59)) is False
    assert scheduler.is_due(row, _at(2026, 11, 27, 9, 0)) is True
    # After it ran once, never again — even days later.
    row = _row("once", "2026-11-27T09:00:00-05:00",
               last="2026-11-27T09:00:00-05:00")
    assert scheduler.is_due(row, _at(2026, 11, 30, 9, 0)) is False
    # A missed once-task still fires at the next sweep.
    assert scheduler.is_due(_row("once", "2026-11-27T09:00:00-05:00"),
                            _at(2026, 11, 28, 9, 0)) is True


def test_daily_uses_local_time_not_utc():
    """A task set for 09:00 fires at the user's 9am. Under the old
    UTC code this row was due at 09:00 UTC = 04:00 Toronto."""
    row = _row("daily", "09:00")
    assert scheduler.is_due(row, _at(2026, 11, 27, 8, 59)) is False
    assert scheduler.is_due(row, _at(2026, 11, 27, 9, 0)) is True
    # 09:00 UTC is 04:00 Toronto — the user's 9am has not come yet.
    assert scheduler.is_due(row, _at(2026, 11, 27, 4, 0)) is False


# --- 7.5 natural-language reminders ----------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("remind me tomorrow at 9",
     ("once", "2026-11-27T09:00:00-05:00")),
    ("remind me to call Alex tomorrow at 9am",
     ("once", "2026-11-27T09:00:00-05:00")),
    ("every weekday at 8", ("cron", "0 8 * * 1-5")),
    ("every Monday at 9", ("weekly", "Mon 09:00")),
    ("every day at 7:30", ("daily", "07:30")),
    ("every morning at 8", ("daily", "08:00")),
    ("every hour", ("interval", "60")),
    ("every 30 minutes", ("interval", "30")),
    ("in 30 minutes", ("once", "2026-11-26T22:30:00-05:00")),
    ("in 2 hours", ("once", "2026-11-27T00:00:00-05:00")),
    ("next Friday at 3pm", ("once", "2026-11-27T15:00:00-05:00")),
    ("remind me kal subah 9 baje", ("once", "2026-11-27T09:00:00-05:00")),
    ("remind me at 9", ("once", "2026-11-27T09:00:00-05:00")),
])
def test_parse_reminder(text, expected):
    # Thursday 2026-11-26 22:00 Toronto.
    parsed = reminders.parse_reminder(text, now=_at(2026, 11, 26, 22, 0))
    assert parsed is not None, text
    assert (parsed["schedule_kind"], parsed["schedule_value"]) == expected
    assert parsed["name"] and parsed["instruction"]


def test_parse_reminder_keeps_the_job():
    parsed = reminders.parse_reminder(
        "remind me to call Alex tomorrow at 9am",
        now=_at(2026, 11, 26, 22, 0))
    assert parsed["name"] == "Reminder: call Alex"
    assert parsed["instruction"] == "Remind me: call Alex"
    parsed = reminders.parse_reminder(
        "remind me to water the plants every day at 7:30",
        now=_at(2026, 11, 26, 22, 0))
    assert parsed["instruction"] == "Remind me: water the plants"


@pytest.mark.parametrize("text", ["", "hello there", "remind me someday",
                                  "every day", "remind me"])
def test_parse_reminder_returns_none_without_a_time(text):
    assert reminders.parse_reminder(
        text, now=_at(2026, 11, 26, 22, 0)) is None


def test_from_text_endpoint_creates_a_real_task(tmp_path):
    client, auth = _authed_headers(tmp_path)
    r = client.post("/api/tasks/from-text",
                    json={"text": "remind me to call Alex tomorrow at 9am"},
                    headers={"host": "127.0.0.1:8898",
                             "x-ora-dot-token": auth["x-ora-dot-token"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["task"]["schedule_kind"] == "once"
    assert body["task"]["instruction"] == "Remind me: call Alex"
    # And it is listed with the rest.
    r = client.get("/api/tasks", headers={"host": "127.0.0.1:8898",
                                          "x-ora-dot-token":
                                          auth["x-ora-dot-token"]})
    assert len(r.json()["tasks"]) == 1


def test_from_text_endpoint_says_so_when_it_cannot_parse(tmp_path):
    client, auth = _authed_headers(tmp_path)
    r = client.post("/api/tasks/from-text", json={"text": "hello there"},
                    headers={"host": "127.0.0.1:8898",
                             "x-ora-dot-token": auth["x-ora-dot-token"]})
    # A validation failure, not a server error: 200 + ok False, the
    # same shape create_task uses — so the message reaches the user.
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "could not find a time" in r.json()["error"]
    assert "tomorrow at 9" in r.json()["error"]


# --- 7.4 morning briefing / digest -----------------------------------------

def test_digest_created_once_and_idempotent(tmp_path):
    db, _ = _setup(tmp_path)
    first = scheduler.create_digest_task(db, time="08:00", days="weekdays")
    assert first["ok"] is True
    assert first["created"] is True
    assert first["task"]["task_type"] == "digest"
    assert first["task"]["schedule_kind"] == "cron"
    assert first["task"]["schedule_value"] == "0 8 * * 1-5"
    second = scheduler.create_digest_task(db, time="08:00", days="weekdays")
    assert second["ok"] is True
    assert second["created"] is False
    assert second["task"]["id"] == first["task"]["id"]
    assert len(scheduler.list_tasks(db)) == 1
    daily = scheduler.create_digest_task(db, time="07:30", days="daily")
    assert daily["created"] is False  # the one digest already exists
    bad = scheduler.create_digest_task(db, time="25:00", days="daily")
    assert bad["ok"] is False


def test_digest_endpoint(tmp_path):
    client, auth = _authed_headers(tmp_path)
    headers = {"host": "127.0.0.1:8898",
               "x-ora-dot-token": auth["x-ora-dot-token"]}
    r = client.post("/api/tasks/digest",
                    json={"time": "08:00", "days": "weekdays"},
                    headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["task"]["name"] == "Morning briefing"
    r = client.post("/api/tasks/digest",
                    json={"time": "08:00", "days": "weekdays"},
                    headers=headers)
    assert r.json()["created"] is False


# --- 7.10 drafts: never silent publish -------------------------------------

def test_scheduled_run_holds_browser_click_and_never_calls_browser(tmp_path, monkeypatch):
    """The gate holds browser_click in a scheduled run — the browser
    driver is never even called, so nothing can be posted."""
    db, settings = _setup(tmp_path)

    def _boom(*args, **kwargs):
        raise AssertionError("the browser must not be touched")

    monkeypatch.setattr("ora_dot.browser.click_element", _boom)
    monkeypatch.setattr("ora_dot.browser.describe_element",
                        lambda *a, **k: None)
    result = tools.run_tool(
        db, settings, "browser_click", {"selector": "#post-btn"},
        gate=gates.Gate.schedule(1))
    assert result["ok"] is False
    assert result["held_for_review"]["tool"] == "browser_click"
    assert "held for review" in result["error"]
    # No approval was opened either — held is not pending.
    assert gates.pending_approvals(db) == []


def test_scheduled_run_holds_browser_fill_without_storing_the_value(tmp_path):
    db, settings = _setup(tmp_path)
    result = tools.run_tool(
        db, settings, "browser_fill",
        {"selector": "#password", "value": "secret-do-not-store"},
        gate=gates.Gate.schedule(1))
    assert result["ok"] is False
    held = result["held_for_review"]
    assert held["tool"] == "browser_fill"
    assert "secret-do-not-store" not in json.dumps(held)
    assert "secret-do-not-store" not in json.dumps(result)


def test_scheduled_run_produces_a_draft_and_never_publishes(tmp_path, monkeypatch):
    """THE 7.10 proof: a scheduled task whose model tries to publish
    (browser_click on a Post button) ends with a pending draft holding
    that action — and the click never ran."""
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(
        "ora_dot.browser.click_element",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("the browser must not be touched")))

    class PostingAdapter:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls == 1:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "browser_click", "arguments": {
                        "selector": "#post-btn"}}}]}
            return {"role": "assistant",
                    "content": "Here is the post, ready for you to review."}

    task = scheduler.create_task(
        db, name="post update", instruction="post the update",
        schedule_kind="interval", schedule_value="60")
    result = asyncio.run(scheduler.run_task(
        db, settings, PostingAdapter(), task["task"]))
    assert result["status"] == "ok"
    assert result["draft_id"]
    assert len(result["held_actions"]) == 1
    assert result["held_actions"][0]["tool"] == "browser_click"
    drafts = scheduler.list_drafts(db, status="pending")
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft["task_id"] == task["task"]["id"]
    assert "ready for you to review" in draft["content"]
    assert draft["held_actions"][0]["tool"] == "browser_click"
    assert draft["status"] == "pending"


def test_scheduled_run_still_does_local_work_and_saves_its_output(tmp_path):
    """The draft rule does not break the standing approval: a file
    write inside a scheduled task still runs (test_3's promise) —
    and its output still waits as a draft."""
    db, settings = _setup(tmp_path)

    class WritingAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "",
                    "tool_calls": [
                        {"function": {"name": "write_file", "arguments": {
                            "path": "hello.txt", "content": "hello"}}}]}

    task = scheduler.create_task(
        db, name="write note", instruction="write hello.txt",
        schedule_kind="interval", schedule_value="60")
    result = asyncio.run(scheduler.run_task(
        db, settings, WritingAdapter(), task["task"]))
    assert result["status"] == "ok"
    assert (tmp_path / "hello.txt").read_text() == "hello"
    assert gates.pending_approvals(db) == []
    drafts = scheduler.list_drafts(db, status="pending")
    assert len(drafts) == 1
    assert drafts[0]["held_actions"] == []
    assert drafts[0]["actions"] == [
        {"tool": "write_file", "ok": True}] or any(
        a["tool"] == "write_file" for a in drafts[0]["actions"])


def test_draft_review_and_dismiss(tmp_path):
    db, _ = _setup(tmp_path)
    task = scheduler.create_task(
        db, name="t", instruction="do it", schedule_kind="interval",
        schedule_value="60")
    draft = scheduler.save_draft(
        db, task_id=task["task"]["id"], title="t", content="hello",
        held=[{"tool": "browser_click", "what": "Click Post"}])
    assert draft["status"] == "pending"
    reviewed = scheduler.review_draft(db, draft["id"])
    assert reviewed["ok"] is True
    assert reviewed["draft"]["status"] == "reviewed"
    again = scheduler.review_draft(db, draft["id"])
    assert again["ok"] is False  # already decided
    second = scheduler.save_draft(
        db, task_id=task["task"]["id"], title="t", content="bye")
    dismissed = scheduler.dismiss_draft(db, second["id"])
    assert dismissed["draft"]["status"] == "dismissed"
    assert len(scheduler.list_drafts(db, status="pending")) == 0


def test_draft_endpoints(tmp_path):
    client, auth = _authed_headers(tmp_path)
    headers = {"host": "127.0.0.1:8898",
               "x-ora-dot-token": auth["x-ora-dot-token"]}
    db = Database(tmp_path / "test.sqlite3")  # the app's DB (see _client)
    task = scheduler.create_task(
        db, name="t", instruction="do it", schedule_kind="interval",
        schedule_value="60")
    scheduler.save_draft(db, task_id=task["task"]["id"], title="t",
                         content="draft text")
    r = client.get("/api/drafts", headers=headers)
    assert r.status_code == 200
    assert len(r.json()["drafts"]) == 1
    draft_id = r.json()["drafts"][0]["id"]
    r = client.get(f"/api/tasks/{task['task']['id']}/drafts",
                   headers=headers)
    assert len(r.json()["drafts"]) == 1
    r = client.post(f"/api/drafts/{draft_id}/review", headers=headers)
    assert r.json()["ok"] is True
    r = client.get("/api/drafts?status=pending", headers=headers)
    assert r.json()["drafts"] == []


# --- 7.3 Windows Task Scheduler --------------------------------------------

def test_windows_trigger_daily_weekly_once():
    now = _at(2026, 11, 26, 22, 0)
    xml = windows_scheduler.build_trigger_xml(
        {"schedule_kind": "daily", "schedule_value": "09:00"}, now=now)
    assert xml is not None
    assert "2026-11-27T09:00:00" in xml  # tomorrow — 09:00 passed today
    assert "ScheduleByDay" in xml
    xml = windows_scheduler.build_trigger_xml(
        {"schedule_kind": "weekly", "schedule_value": "Mon 09:00"},
        now=now)
    assert xml is not None
    assert "2026-11-30T09:00:00" in xml  # next Monday
    assert "<Monday />" in xml
    xml = windows_scheduler.build_trigger_xml(
        {"schedule_kind": "once",
         "schedule_value": "2026-11-27T09:00:00-05:00"}, now=now)
    assert xml is not None
    assert "2026-11-27T09:00:00" in xml
    assert "TimeTrigger" in xml
    # Interval and cron have no exact Windows trigger — the sweeper
    # covers them, so the builder says so instead of lying.
    assert windows_scheduler.build_trigger_xml(
        {"schedule_kind": "interval", "schedule_value": "60"},
        now=now) is None
    assert windows_scheduler.build_trigger_xml(
        {"schedule_kind": "cron", "schedule_value": "0 9 * * 1-5"},
        now=now) is None
    # A once-task in the past has no trigger either.
    assert windows_scheduler.build_trigger_xml(
        {"schedule_kind": "once",
         "schedule_value": "2026-11-25T09:00:00-05:00"}, now=now) is None


def test_windows_task_xml_wakes_the_pc():
    xml = windows_scheduler.build_task_xml(
        name="ORA Dot - Task 3", description="test task",
        command="C:\\Dot\\.venv\\Scripts\\python.exe",
        arguments="-m ora_dot.scheduler_cli --task 3",
        working_dir="C:\\Dot\\backend",
        triggers_xml="<TimeTrigger><StartBoundary>2026-11-27T09:00:00"
                     "</StartBoundary></TimeTrigger>")
    assert "<WakeToRun>true</WakeToRun>" in xml
    assert "scheduler_cli --task 3" in xml
    assert "DisallowStartIfOnBatteries>false" in xml
    assert "ExecutionTimeLimit>PT1H" in xml
    sweeper = windows_scheduler.build_sweeper_trigger_xml(
        now=_at(2026, 11, 26, 22, 0))
    assert "<Interval>PT15M</Interval>" in sweeper


def test_windows_functions_are_honest_on_linux(tmp_path):
    db, _ = _setup(tmp_path)
    assert windows_scheduler.is_windows() is False
    task = scheduler.create_task(
        db, name="t", instruction="do it", schedule_kind="daily",
        schedule_value="09:00")["task"]
    result = windows_scheduler.register_task(task)
    assert result["ok"] is False
    assert "Windows" in result["error"]
    assert windows_scheduler.sync_windows_tasks(db)["ok"] is False
    status = windows_scheduler.windows_status(db)
    assert status["supported"] is False
    assert status["enabled_tasks"] == 1


def test_windows_sync_registers_missing_and_removes_stale(
        tmp_path, monkeypatch):
    """Sync logic with the PowerShell call mocked: missing tasks get
    registered (XML carries WakeToRun + the right --task id), stale
    ones get unregistered, and the sweeper is registered too."""
    db, _ = _setup(tmp_path)
    task = scheduler.create_task(
        db, name="daily job", instruction="do it",
        schedule_kind="daily", schedule_value="09:00")["task"]
    calls = []

    def fake_powershell(script, timeout=60):
        calls.append(script)
        if "Get-ScheduledTask" in script:
            return {"ok": True,
                    "stdout": "ORA Dot - Task 99\nORA Dot Scheduler\n",
                    "stderr": ""}
        return {"ok": True, "stdout": "registered", "stderr": ""}

    monkeypatch.setattr(windows_scheduler, "is_windows", lambda: True)
    monkeypatch.setattr(windows_scheduler, "_powershell", fake_powershell)
    result = windows_scheduler.sync_windows_tasks(
        db, install_dir=tmp_path, now=_at(2026, 11, 26, 22, 0))
    assert result["ok"] is True, result
    assert "ORA Dot - Task 1" in result["registered"]
    assert "ORA Dot - Task 99" in result["removed"]
    register_calls = [c for c in calls if "Register-ScheduledTask" in c]
    assert any("--task 1" in c and "WakeToRun" in c
               for c in register_calls)
    assert any("ORA Dot Scheduler" in c for c in register_calls)
    assert any("Unregister-ScheduledTask" in c
               and "Task 99" in c for c in calls)


def test_windows_status_endpoint_on_linux(tmp_path):
    client, auth = _authed_headers(tmp_path)
    headers = {"host": "127.0.0.1:8898",
               "x-ora-dot-token": auth["x-ora-dot-token"]}
    r = client.get("/api/scheduler/windows-status", headers=headers)
    assert r.status_code == 200
    assert r.json()["supported"] is False
    r = client.post("/api/scheduler/windows-sync", headers=headers)
    assert r.json()["ok"] is False
    assert "Windows" in r.json()["error"]


# --- headless runner (scheduler_cli, used by the Windows tasks) -----------

def test_cli_due_on_empty_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    code = cli_main(["--due"])
    assert code == 0
    summary = json.loads(capsys.readouterr().out.strip())
    assert summary == {"ok": True, "ran": 0, "results": [],
                       "draft_ids": []}


def test_cli_unknown_task_exits_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    code = cli_main(["--task", "99"])
    assert code == 1
    summary = json.loads(capsys.readouterr().out.strip())
    assert summary["ok"] is False
    assert "not found" in summary["error"]


def test_cli_runs_one_task_headlessly(tmp_path, monkeypatch, capsys):
    """The exact command the Windows task runs: --task <id> runs the
    task through the same run_task (draft rule included) and exits 0.
    The Ollama URL is pointed at a dead port on purpose, so the run
    records a failure deterministically — a stub Ollama left running
    on 11434 by another lane's Playwright check must not flip this
    test. The runner still finished, which is what exit 0 means."""
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ORA_DOT_OLLAMA_URL", "http://127.0.0.1:11999")
    db = Database(tmp_path / "ora.sqlite3")
    task = scheduler.create_task(
        db, name="cli job", instruction="do it",
        schedule_kind="interval", schedule_value="60")
    assert task["ok"] is True
    code = cli_main(["--task", str(task["task"]["id"])])
    assert code == 0
    summary = json.loads(capsys.readouterr().out.strip())
    assert summary["ok"] is True
    assert summary["ran"] == [task["task"]["id"]]
    after = scheduler.get_task(db, task["task"]["id"])
    assert after["last_status"] == "failed"  # no Ollama on the VM


# --- v12 migration ---------------------------------------------------------

def test_v12_migration_adds_task_type_and_drafts_to_v11_db(tmp_path):
    """A database created by v11 (no task_type column, no drafts
    table) gets both on open — the way a real user's database
    upgrades."""
    path = tmp_path / "old.db"
    import sqlite3
    conn = sqlite3.connect(str(path))
    conn.executescript("""
CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY);
INSERT INTO schema_migrations (version) VALUES (11);
CREATE TABLE scheduled_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    instruction TEXT NOT NULL,
    schedule_kind TEXT NOT NULL,
    schedule_value TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_run_at TEXT,
    last_status TEXT,
    last_detail TEXT NOT NULL DEFAULT ''
);
""")
    conn.commit()
    conn.close()
    db = Database(path)
    cols = {r[1] for r in db.query("PRAGMA table_info(scheduled_tasks)")}
    assert "task_type" in cols
    tables = {r[0] for r in db.query(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "scheduled_drafts" in tables
    versions = {r[0] for r in db.query(
        "SELECT version FROM schema_migrations")}
    assert 12 in versions
