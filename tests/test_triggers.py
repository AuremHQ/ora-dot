"""Dot Automations — triggers (Phase 2, MausBot borrow-list item 2).

One-sentence trigger creation in chat + Triggers page backing:
time triggers reuse the scheduler; Gmail-poll app events and a
loopback webhook receiver are the new event sources. The gate
stays: a trigger run never publishes or sends, and its output
waits as a draft — plus one short line in the bot's chat, because
chat is the surface (Teji's rule).

TDD red-first: these tests were written before triggers.py,
the v22 migration, the hook routes and the chat surfacing.
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import scheduler
from ora_dot.config import Settings
from ora_dot.database import Database

try:  # tests/ is a package (has __init__.py) under pytest
    from tests.test_mcp_connectors import FakeGmailTransport
    from tests.test_p0_security import LOCAL, _authed_headers, _loopback_client
except ImportError:  # direct file run
    from test_mcp_connectors import FakeGmailTransport
    from test_p0_security import LOCAL, _authed_headers, _loopback_client

TORONTO = ZoneInfo("America/Toronto")


def _setup(tmp_path):
    return Database(tmp_path / "t.db"), Settings(
        data_dir=tmp_path, workdir=tmp_path, model="qwen3:8b")


def _at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=TORONTO)


class _OkAdapter:
    """A model that just answers — no tools, no publish attempts."""

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "Done — here is the summary."}


# --- v22 migration ---------------------------------------------------------

def test_migration_v22_adds_trigger_columns_and_events_table(tmp_path):
    """A fresh database has the trigger columns on scheduled_tasks
    (defaults: time trigger, main bot, no match, no secret) and the
    trigger_events table."""
    from ora_dot import triggers

    db, _ = _setup(tmp_path)
    cols = {r["name"] for r in db.query(
        "PRAGMA table_info(scheduled_tasks)")}
    for col in ("trigger_kind", "bot_id", "event_match_json",
                "webhook_secret_hash"):
        assert col in cols
    tables = {r["name"] for r in db.query(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "trigger_events" in tables
    assert triggers.TRIGGER_KINDS == ("schedule", "gmail", "webhook")


def test_old_rows_backfill_to_time_triggers(tmp_path):
    """A task created before v22 reads as a schedule trigger for the
    main bot — the old behaviour, unchanged."""
    db, _ = _setup(tmp_path)
    made = scheduler.create_task(
        db, name="old", instruction="do it", schedule_kind="daily",
        schedule_value="09:00")
    assert made["ok"] is True
    task = made["task"]
    assert task["trigger_kind"] == "schedule"
    assert task["bot_id"] == "main"
    assert task["event_match"] == {}
    assert task["has_webhook_secret"] is False
    assert task["next_run_at"] is not None


# --- one-sentence parsing ---------------------------------------------------

def test_parse_trigger_text_time_sentence():
    """A time sentence is a schedule trigger — same parse as the
    reminder, wrapped in the trigger shape."""
    from ora_dot import triggers

    parsed = triggers.parse_trigger_text(
        "every weekday at 9, summarise my inbox",
        now=_at(2026, 12, 10, 8, 0))
    assert parsed is not None
    assert parsed["trigger_kind"] == "schedule"
    assert parsed["schedule_kind"] == "cron"
    assert parsed["schedule_value"] == "0 9 * * 1-5"
    assert "summarise my inbox" in parsed["instruction"]


def test_parse_trigger_text_gmail_sentence():
    """'When an email from X arrives, <job>' is a gmail trigger —
    the sender is the match, the rest is the job."""
    from ora_dot import triggers

    parsed = triggers.parse_trigger_text(
        "when an email from Acme arrives, draft a reply",
        now=_at(2026, 12, 10, 8, 0))
    assert parsed is not None
    assert parsed["trigger_kind"] == "gmail"
    assert parsed["event_match"] == {"from_contains": "Acme"}
    assert "draft a reply" in parsed["instruction"]
    assert parsed["name"].startswith("Email from Acme")


def test_parse_trigger_text_gmail_sentence_with_subject():
    from ora_dot import triggers

    parsed = triggers.parse_trigger_text(
        "whenever I get an email from Acme with subject invoice, "
        "summarise it for me",
        now=_at(2026, 12, 10, 8, 0))
    assert parsed is not None
    assert parsed["trigger_kind"] == "gmail"
    assert parsed["event_match"] == {"from_contains": "Acme",
                                     "subject_contains": "invoice"}


def test_parse_trigger_text_webhook_sentence():
    from ora_dot import triggers

    parsed = triggers.parse_trigger_text(
        "when a webhook to acme-order arrives, summarise the order",
        now=_at(2026, 12, 10, 8, 0))
    assert parsed is not None
    assert parsed["trigger_kind"] == "webhook"
    assert parsed["event_match"] == {"path": "acme-order"}
    assert "summarise the order" in parsed["instruction"]


def test_parse_trigger_text_returns_none_for_plain_chat():
    from ora_dot import triggers

    assert triggers.parse_trigger_text(
        "hello there", now=_at(2026, 12, 10, 8, 0)) is None
    assert triggers.parse_trigger_text(
        "what is the weather like", now=_at(2026, 12, 10, 8, 0)) is None


# --- gmail matching ---------------------------------------------------------

def test_match_gmail_message():
    from ora_dot import triggers

    msg = {"from": "Priya Sharma <priya@acme.com>",
           "subject": "Invoice 42 for December"}
    assert triggers.match_gmail_message(
        {"from_contains": "acme"}, msg) is True
    assert triggers.match_gmail_message(
        {"from_contains": "ACME"}, msg) is True  # case-insensitive
    assert triggers.match_gmail_message(
        {"from_contains": "acme", "subject_contains": "invoice"},
        msg) is True
    assert triggers.match_gmail_message(
        {"from_contains": "acme", "subject_contains": "refund"},
        msg) is False
    assert triggers.match_gmail_message(
        {"from_contains": "other"}, msg) is False


# --- trigger creation -------------------------------------------------------

def test_create_trigger_validates_kind_and_match(tmp_path):
    from ora_dot import triggers

    db, _ = _setup(tmp_path)
    bad = triggers.create_trigger(
        db, name="x", instruction="do it", trigger_kind="smoke-signal",
        schedule_kind="daily", schedule_value="09:00")
    assert bad["ok"] is False
    assert "trigger_kind" in bad["error"]
    no_match = triggers.create_trigger(
        db, name="x", instruction="do it", trigger_kind="gmail",
        schedule_kind="interval", schedule_value="15",
        event_match={})
    assert no_match["ok"] is False
    assert "match" in no_match["error"]
    no_path = triggers.create_trigger(
        db, name="x", instruction="do it", trigger_kind="webhook",
        schedule_kind="interval", schedule_value="15",
        event_match={})
    assert no_path["ok"] is False
    assert "path" in no_path["error"]


def test_create_webhook_trigger_returns_secret_once_and_stores_hash(tmp_path):
    """The secret is shown once, at creation. What is stored is
    only its hash — the secret itself is never in the database, the
    task row, or a log."""
    import hashlib
    import json

    from ora_dot import triggers

    db, _ = _setup(tmp_path)
    made = triggers.create_trigger(
        db, name="Acme orders", instruction="summarise the order",
        trigger_kind="webhook", schedule_kind="interval",
        schedule_value="15", event_match={"path": "acme-order"})
    assert made["ok"] is True
    secret = made["webhook_secret"]
    assert secret and len(secret) >= 20
    task = made["task"]
    assert task["has_webhook_secret"] is True
    assert "webhook_secret" not in task
    row = db.query_one(
        "SELECT webhook_secret_hash FROM scheduled_tasks WHERE id = ?",
        (task["id"],))
    assert row["webhook_secret_hash"] == hashlib.sha256(
        secret.encode("ascii")).hexdigest()
    assert secret not in json.dumps(dict(row))
    assert triggers.verify_webhook_secret(db, task["id"], secret) is True
    assert triggers.verify_webhook_secret(db, task["id"], "wrong") is False


def test_create_gmail_trigger_stores_match(tmp_path):
    from ora_dot import triggers

    db, _ = _setup(tmp_path)
    made = triggers.create_trigger(
        db, name="Email from Acme", instruction="draft a reply",
        trigger_kind="gmail", schedule_kind="interval",
        schedule_value="15",
        event_match={"from_contains": "acme@example.com"})
    assert made["ok"] is True
    assert made["task"]["trigger_kind"] == "gmail"
    assert made["task"]["event_match"] == {
        "from_contains": "acme@example.com"}


# --- time-due + next run -----------------------------------------------------

def test_event_triggers_never_fire_from_the_time_loop(tmp_path):
    """A gmail/webhook row is never time-due, whatever its stored
    schedule columns say — the time loop only fires schedule
    triggers."""
    from ora_dot import triggers

    db, _ = _setup(tmp_path)
    made = triggers.create_trigger(
        db, name="Email from Acme", instruction="draft a reply",
        trigger_kind="gmail", schedule_kind="interval",
        schedule_value="1",
        event_match={"from_contains": "acme"})
    assert made["ok"] is True
    row = db.query_one(
        "SELECT * FROM scheduled_tasks WHERE id = ?",
        (made["task"]["id"],))
    assert scheduler.is_due(row, _at(2026, 12, 10, 9, 0)) is False
    assert scheduler.due_tasks(db, _at(2026, 12, 10, 9, 0)) == []


def test_next_due_covers_every_kind():
    # Daily at 09:00, now 08:00 -> today 09:00; now 10:00 -> tomorrow.
    assert scheduler.next_due(
        {"schedule_kind": "daily", "schedule_value": "09:00",
         "last_run_at": None, "trigger_kind": "schedule"},
        _at(2026, 12, 10, 8, 0)) == _at(2026, 12, 10, 9, 0)
    assert scheduler.next_due(
        {"schedule_kind": "daily", "schedule_value": "09:00",
         "last_run_at": None, "trigger_kind": "schedule"},
        _at(2026, 12, 10, 10, 0)) == _at(2026, 12, 11, 9, 0)
    # Weekly Mon 09:00 from a Thursday -> next Monday.
    assert scheduler.next_due(
        {"schedule_kind": "weekly", "schedule_value": "Mon 09:00",
         "last_run_at": None, "trigger_kind": "schedule"},
        _at(2026, 12, 10, 8, 0)) == _at(2026, 12, 14, 9, 0)
    # Cron weekdays 09:00 from Friday 10:00 -> Monday 09:00.
    assert scheduler.next_due(
        {"schedule_kind": "cron", "schedule_value": "0 9 * * 1-5",
         "last_run_at": None, "trigger_kind": "schedule"},
        _at(2026, 12, 11, 10, 0)) == _at(2026, 12, 14, 9, 0)
    # Interval 60 from last run 08:30 -> 09:30.
    assert scheduler.next_due(
        {"schedule_kind": "interval", "schedule_value": "60",
         "last_run_at": "2026-12-10T08:30:00-05:00",
         "trigger_kind": "schedule"},
        _at(2026, 12, 10, 8, 45)) == _at(2026, 12, 10, 9, 30)
    # Once in the future -> that time; once in the past -> None.
    assert scheduler.next_due(
        {"schedule_kind": "once",
         "schedule_value": "2026-12-12T09:00:00-05:00",
         "last_run_at": None, "trigger_kind": "schedule"},
        _at(2026, 12, 10, 8, 0)) == _at(2026, 12, 12, 9, 0)
    assert scheduler.next_due(
        {"schedule_kind": "once",
         "schedule_value": "2026-12-09T09:00:00-05:00",
         "last_run_at": None, "trigger_kind": "schedule"},
        _at(2026, 12, 10, 8, 0)) is None
    # Event triggers have no next time — they fire on events.
    assert scheduler.next_due(
        {"schedule_kind": "interval", "schedule_value": "15",
         "last_run_at": None, "trigger_kind": "gmail"},
        _at(2026, 12, 10, 8, 0)) is None


# --- chat surfacing ----------------------------------------------------------

def test_run_task_posts_one_line_in_the_bots_chat(tmp_path):
    """Teji's rule: a firing surfaces in chat. A scheduled run
    opens its own thread (existing scheduler behaviour); the
    surfacing line lands at the end of that thread, after the
    run's own turn — so opening the bot's chat shows what fired
    and what it said. A second run opens a second thread, each
    ending with its own line."""
    db, settings = _setup(tmp_path)
    task = scheduler.create_task(
        db, name="morning inbox", instruction="summarise my inbox",
        schedule_kind="interval", schedule_value="60")
    assert task["ok"] is True
    result = asyncio.run(scheduler.run_task(
        db, settings, _OkAdapter(), task["task"]))
    assert result["status"] == "ok"
    rows = db.query(
        "SELECT id FROM conversations WHERE bot_id = 'main' "
        "ORDER BY updated_at DESC")
    assert len(rows) == 1
    msgs = db.query(
        "SELECT role, content FROM messages WHERE conversation_id = ? "
        "ORDER BY id ASC", (rows[0]["id"],))
    # The run's turn (user instruction + assistant reply) plus the
    # surfacing line, last.
    assert len(msgs) == 3
    assert msgs[0]["role"] == "user"
    assert msgs[1]["role"] == "assistant"
    assert msgs[2]["role"] == "assistant"
    assert "morning inbox" in msgs[2]["content"]
    assert "summary" in msgs[2]["content"]
    assert "Triggers" in msgs[2]["content"]
    # Second run: its own thread, also ending with the line.
    asyncio.run(scheduler.run_task(
        db, settings, _OkAdapter(), task["task"]))
    rows2 = db.query(
        "SELECT id FROM conversations WHERE bot_id = 'main' "
        "ORDER BY updated_at DESC")
    assert len(rows2) == 2
    last2 = db.query(
        "SELECT content FROM messages WHERE conversation_id = ? "
        "ORDER BY id DESC LIMIT 1", (rows2[0]["id"],))
    assert "morning inbox" in last2[0]["content"]


# --- Gmail poll ---------------------------------------------------------------

def test_gmail_poll_fires_matching_mail_once_then_never_again(tmp_path):
    """A new matching email fires the trigger (draft + chat line);
    a second poll with the same inbox does NOT fire again — the
    event log is the seen-set."""
    from ora_dot import gmail, triggers

    transport = FakeGmailTransport()
    try:
        db, settings = _setup(tmp_path)
        gmail.set_fake_transport(transport)
        made = triggers.create_trigger(
            db, name="Email from Acme", instruction="draft a reply",
            trigger_kind="gmail", schedule_kind="interval",
            schedule_value="15",
            event_match={"from_contains": "alex@example.com"})
        assert made["ok"] is True
        # m1 is from alex@example.com (Invoice 42); m2 is bob's.
        fired = asyncio.run(triggers.poll_gmail_triggers(
            db, settings, _OkAdapter(), skill_registry=None))
        assert fired == [{"trigger_id": made["task"]["id"],
                          "message_id": "m1", "status": "ok"}]
        assert len(scheduler.list_drafts(db, status="pending")) == 1
        events = triggers.list_events(db, made["task"]["id"])
        assert len(events) == 1
        assert events[0]["external_id"] == "m1"
        assert events[0]["source"] == "gmail"
        # Second poll: same inbox, nothing new — no second firing.
        fired2 = asyncio.run(triggers.poll_gmail_triggers(
            db, settings, _OkAdapter(), skill_registry=None))
        assert fired2 == []
        assert len(scheduler.list_drafts(db, status="pending")) == 1
    finally:
        gmail.clear_fake_transport()


def test_gmail_poll_ignores_non_matching_mail(tmp_path):
    from ora_dot import gmail, triggers

    transport = FakeGmailTransport()
    try:
        db, settings = _setup(tmp_path)
        gmail.set_fake_transport(transport)
        made = triggers.create_trigger(
            db, name="Email from nobody", instruction="draft a reply",
            trigger_kind="gmail", schedule_kind="interval",
            schedule_value="15",
            event_match={"from_contains": "nobody@example.com"})
        assert made["ok"] is True
        fired = asyncio.run(triggers.poll_gmail_triggers(
            db, settings, _OkAdapter(), skill_registry=None))
        assert fired == []
        assert triggers.list_events(db, made["task"]["id"]) == []
    finally:
        gmail.clear_fake_transport()


def test_gmail_poll_skips_when_nothing_to_poll(tmp_path):
    """No gmail triggers, or Gmail not connected: the poll is a
    silent no-op, never an error."""
    from ora_dot import triggers

    db, settings = _setup(tmp_path)
    assert asyncio.run(triggers.poll_gmail_triggers(
        db, settings, _OkAdapter(), skill_registry=None)) == []


# --- undo ---------------------------------------------------------------------

def test_undo_dismisses_the_latest_pending_draft(tmp_path):
    """Undo = the last firing's output dies: its latest pending
    draft is dismissed (held actions die with it), and a second
    undo says plainly there is nothing left to undo."""
    from ora_dot import triggers

    db, settings = _setup(tmp_path)
    task = scheduler.create_task(
        db, name="t", instruction="do it", schedule_kind="interval",
        schedule_value="60")
    asyncio.run(scheduler.run_task(
        db, settings, _OkAdapter(), task["task"]))
    assert len(scheduler.list_drafts(db, status="pending")) == 1
    undone = triggers.undo_last_run(db, task["task"]["id"])
    assert undone["ok"] is True
    assert undone["draft"]["status"] == "dismissed"
    assert scheduler.list_drafts(db, status="pending") == []
    again = triggers.undo_last_run(db, task["task"]["id"])
    assert again["ok"] is False
    assert "nothing to undo" in again["error"]
    missing = triggers.undo_last_run(db, 999999)
    assert missing["ok"] is False


# --- API -----------------------------------------------------------------------

def test_api_create_gmail_trigger_and_list_it(tmp_path):
    client, auth = _authed_headers(tmp_path)
    r = client.post("/api/tasks", json={
        "name": "Email from Acme", "instruction": "draft a reply",
        "schedule_kind": "interval", "schedule_value": "15",
        "trigger_kind": "gmail",
        "event_match": {"from_contains": "acme@example.com"},
    }, headers={**LOCAL, **auth})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["task"]["trigger_kind"] == "gmail"
    assert body["task"]["event_match"] == {
        "from_contains": "acme@example.com"}
    r = client.get("/api/tasks", headers={**LOCAL, **auth})
    assert len(r.json()["tasks"]) == 1


def test_api_from_text_creates_event_trigger(tmp_path):
    client, auth = _authed_headers(tmp_path)
    r = client.post("/api/tasks/from-text", json={
        "text": "when an email from Acme arrives, draft a reply"},
        headers={**LOCAL, **auth})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["task"]["trigger_kind"] == "gmail"
    assert body["task"]["event_match"] == {"from_contains": "Acme"}


def test_api_from_text_webhook_returns_secret_once(tmp_path):
    client, auth = _authed_headers(tmp_path)
    r = client.post("/api/tasks/from-text", json={
        "text": "when a webhook to acme-order arrives, summarise it"},
        headers={**LOCAL, **auth})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["task"]["trigger_kind"] == "webhook"
    assert body.get("webhook_secret")
    # The list endpoint never shows the secret VALUE again (the
    # boolean has_webhook_secret flag is fine — it is not the secret).
    secret = body["webhook_secret"]
    r = client.get("/api/tasks", headers={**LOCAL, **auth})
    assert secret not in r.text


def test_api_hook_health_is_public_and_loopback_only(tmp_path):
    client, _ = _authed_headers(tmp_path)
    # No desktop token needed — the hook secret is the auth.
    r = _loopback_client(client).get("/api/hooks/health",
                                     headers={**LOCAL})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "service": "ora-dot-hooks"}
    # A non-loopback host is refused even though the tunnel
    # hostname is allowed by the middleware (see _client:
    # public_url is set) — hooks are loopback-only, full stop.
    r = client.get("/api/hooks/health",
                   headers={"host": "phone.tunnel.example"})
    assert r.status_code == 403


def test_api_hook_fire_needs_the_secret(tmp_path):
    from ora_dot import triggers

    client, _ = _authed_headers(tmp_path)
    db = client.app.state.db
    made = triggers.create_trigger(
        db, name="Acme orders", instruction="summarise the order",
        trigger_kind="webhook", schedule_kind="interval",
        schedule_value="15", event_match={"path": "acme-order"})
    secret = made["webhook_secret"]
    # No secret / wrong secret / unknown path: the SAME 401, so a
    # prober learns nothing.
    for url, headers in [
            ("/api/hooks/acme-order", {**LOCAL}),
            ("/api/hooks/acme-order",
             {**LOCAL, "X-Dot-Hook-Secret": "wrong"}),
            ("/api/hooks/no-such-hook",
             {**LOCAL, "X-Dot-Hook-Secret": secret}),
    ]:
        r = _loopback_client(client).post(url, json={"order": "42"},
                                          headers=headers)
        assert r.status_code == 401, (url, r.text)
        assert r.json()["error"] == "unknown webhook or wrong secret"
    # The right secret fires it: the event is recorded and the run
    # result comes back (PlainAdapter answers "ok").
    r = _loopback_client(client).post(
        "/api/hooks/acme-order", json={"order": "42"},
        headers={**LOCAL, "X-Dot-Hook-Secret": secret})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["run"]["status"] == "ok"
    events = triggers.list_events(db, made["task"]["id"])
    assert len(events) == 1
    assert events[0]["source"] == "webhook"
    # The run's output waited as a draft, never published.
    assert len(scheduler.list_drafts(db, status="pending")) == 1


def test_api_hook_fire_from_non_loopback_host_is_refused(tmp_path):
    from ora_dot import triggers

    client, _ = _authed_headers(tmp_path)
    db = client.app.state.db
    made = triggers.create_trigger(
        db, name="Acme orders", instruction="summarise the order",
        trigger_kind="webhook", schedule_kind="interval",
        schedule_value="15", event_match={"path": "acme-order"})
    r = client.post("/api/hooks/acme-order", json={},
                    headers={"host": "phone.tunnel.example",
                             "X-Dot-Hook-Secret": made["webhook_secret"]})
    assert r.status_code == 403


def test_api_trigger_events_and_undo(tmp_path):
    from ora_dot import triggers

    client, auth = _authed_headers(tmp_path)
    db = client.app.state.db
    made = triggers.create_trigger(
        db, name="Acme orders", instruction="summarise the order",
        trigger_kind="webhook", schedule_kind="interval",
        schedule_value="15", event_match={"path": "acme-order"})
    tid = made["task"]["id"]
    r = _loopback_client(client).post(
        "/api/hooks/acme-order", json={"order": "1"},
        headers={**LOCAL,
                 "X-Dot-Hook-Secret": made["webhook_secret"]})
    assert r.status_code == 200, r.text
    r = client.get(f"/api/triggers/{tid}/events",
                   headers={**LOCAL, **auth})
    assert r.status_code == 200
    assert len(r.json()["events"]) == 1
    r = client.get("/api/triggers/events", headers={**LOCAL, **auth})
    assert len(r.json()["events"]) == 1
    r = client.post(f"/api/tasks/{tid}/undo", headers={**LOCAL, **auth})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["draft"]["status"] == "dismissed"
