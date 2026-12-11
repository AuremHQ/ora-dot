"""Dot Automations — triggers (Phase 2, MausBot borrow-list item 2:
one-sentence automations).

A trigger is a scheduled task with an event source — see
scheduler.py for the storage (scheduled_tasks + trigger_events,
schema v22). Three kinds:

- 'schedule' — fires on time (daily/weekly/cron/interval/once).
- 'gmail' — fires when a matching email arrives. Gmail has no
  push here, so Dot polls it every 15 minutes (MausBot's cadence)
  while Dot is open; the event log is the seen-set, so the same
  email never fires twice. A firing is draft-only — it never
  sends, per the scheduler gate.
- 'webhook' — fires when its loopback hook is called:
  POST /api/hooks/<path> with the per-trigger secret. The secret
  is shown once at creation and only its SHA-256 hash is stored.

What this module never does: fire anything while Dot is closed
(the Windows Task Scheduler sync covers time triggers only —
event triggers need Dot open; that is the deferred next step),
send or publish anything (the scheduler gate holds that), or
store a secret in plaintext.
"""

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from datetime import datetime

from . import audit, gmail, reminders, scheduler
from .database import Database

TRIGGER_KINDS = scheduler.TRIGGER_KINDS

# Gmail poll cadence (MausBot checks Gmail every 15 min). The
# config value ORA_DOT_GMAIL_POLL_SECONDS overrides it.
GMAIL_POLL_SECONDS = 900

# One firing per new email, at most this many per trigger per poll
# — a full inbox must never fire 25 runs at once.
MAX_FIRINGS_PER_POLL = 5

# How much of the firing email / webhook body goes into the run's
# instruction — enough to act on, never a whole mailbox.
_EVENT_CONTEXT_CAP = 2000


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _public_event(row) -> dict:
    return {
        "id": row["id"],
        "trigger_id": row["trigger_id"],
        "source": row["source"],
        "external_id": row["external_id"],
        "detail": row["detail"],
        "seen_at": row["seen_at"],
        "run_status": row["run_status"],
    }


# --- one-sentence parsing ---------------------------------------------------

_GMAIL_RE = re.compile(
    r"\bwhen(?:ever)?\s+(?:i\s+get\s+)?(?:an?\s+)?email\s+from\s+"
    r"(?P<sender>[^,;]+?)"
    r"(?=\s+with\s+subject\s+|\s+arrives?\b|\s+comes?\s+in\b|\s*,|\s*$)"
    r"(?:\s+with\s+subject\s+(?P<subject>[^,;]+?)"
    r"(?=\s+arrives?\b|\s+comes?\s+in\b|\s*,|\s*$))?"
    r"\s*(?:arrives?|comes?\s+in)?\s*,?\s*(?P<job>.+)$",
    re.IGNORECASE | re.DOTALL)
_WEBHOOK_RE = re.compile(
    r"\bwhen\s+(?:a\s+)?webhook\s+to\s+(?P<path>[A-Za-z0-9][\w\-]*)"
    r"\s+arrives?\s*,?\s*(?P<job>.+)$",
    re.IGNORECASE | re.DOTALL)
_WEBHOOK_RE2 = re.compile(
    r"\bwhen\s+the\s+(?P<path>[A-Za-z0-9][\w\-]*)\s+webhook\s+fires?"
    r"\s*,?\s*(?P<job>.+)$",
    re.IGNORECASE | re.DOTALL)


def _short(text: str, limit: int = 40) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text[:limit]


def parse_trigger_text(text: str, now: datetime | None = None) -> dict | None:
    """One sentence -> a trigger definition, or None when the words
    name neither a time nor an event. Time sentences are the
    reminder parse, wrapped in the trigger shape; event sentences
    are matched here.

    Returns {name, instruction, trigger_kind, schedule_kind,
    schedule_value, event_match, bot_id} ready for create_trigger.
    Event triggers store an interval schedule (the poll cadence is
    the loop's, not the row's) — they never fire from the time
    loop; is_due refuses them.
    """
    if not text or not text.strip():
        return None
    text = text.strip()
    now = now or datetime.now().astimezone()

    m = _GMAIL_RE.search(text)
    if m:
        sender = (m.group("sender") or "").strip(" \"'.")
        subject = (m.group("subject") or "").strip(" \"'.")
        job = (m.group("job") or "").strip()
        if sender and job:
            event_match: dict = {"from_contains": sender}
            if subject:
                event_match["subject_contains"] = subject
            return {
                "name": f"Email from {_short(sender, 30)}"
                        + (f": {_short(job, 30)}" if job else ""),
                "instruction": job,
                "trigger_kind": "gmail",
                "schedule_kind": "interval",
                "schedule_value": str(GMAIL_POLL_SECONDS // 60),
                "event_match": event_match,
                "bot_id": "main",
            }
    for pattern in (_WEBHOOK_RE, _WEBHOOK_RE2):
        m = pattern.search(text)
        if m:
            path = (m.group("path") or "").strip()
            job = (m.group("job") or "").strip()
            if path and job:
                return {
                    "name": f"Webhook {path}: {_short(job, 30)}",
                    "instruction": job,
                    "trigger_kind": "webhook",
                    "schedule_kind": "interval",
                    "schedule_value": str(GMAIL_POLL_SECONDS // 60),
                    "event_match": {"path": path},
                    "bot_id": "main",
                }
    parsed = reminders.parse_reminder(text, now=now)
    if parsed is None:
        return None
    return {
        "name": parsed["name"],
        "instruction": parsed["instruction"],
        "trigger_kind": "schedule",
        "schedule_kind": parsed["schedule_kind"],
        "schedule_value": parsed["schedule_value"],
        "event_match": {},
        "bot_id": "main",
    }


# --- Gmail matching ----------------------------------------------------------

def match_gmail_message(event_match: dict, message: dict) -> bool:
    """Does this Gmail message fire the trigger? Every match field
    present must match (case-insensitive substring)."""
    sender = (event_match.get("from_contains") or "").strip()
    if sender and sender.lower() not in (message.get("from") or "").lower():
        return False
    subject = (event_match.get("subject_contains") or "").strip()
    return not (subject and subject.lower() not in (
        message.get("subject") or "").lower())


# --- webhook secret -----------------------------------------------------------

def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def verify_webhook_secret(db: Database, task_id: int,
                          presented: str | None) -> bool:
    """The presented secret, hashed, against the stored hash.
    Reads the raw row — _public rows never carry the hash. A
    missing hash or a missing secret never verifies."""
    if not presented:
        return False
    row = db.query_one(
        "SELECT webhook_secret_hash FROM scheduled_tasks WHERE id = ?",
        (task_id,))
    stored = row["webhook_secret_hash"] if row is not None else ""
    if not stored:
        return False
    return hmac.compare_digest(
        stored, hashlib.sha256(presented.encode("ascii")).hexdigest())


# --- trigger CRUD (on top of scheduler.create_task) ---------------------------

def create_trigger(db: Database, *, name: str, instruction: str,
                   trigger_kind: str, schedule_kind: str,
                   schedule_value: str, bot_id: str = "main",
                   event_match: dict | None = None) -> dict:
    """Create a trigger. For a webhook trigger this also generates
    the secret — returned ONCE in the result (webhook_secret); the
    row stores only its hash. Creating a trigger IS the one-time
    approval, like creating a scheduled task."""
    event_match = dict(event_match or {})
    secret = None
    secret_hash = ""
    if trigger_kind == "webhook":
        secret = secrets.token_urlsafe(24)
        secret_hash = hash_secret(secret)
    result = scheduler.create_task(
        db, name=name, instruction=instruction,
        schedule_kind=schedule_kind, schedule_value=schedule_value,
        trigger_kind=trigger_kind, bot_id=bot_id,
        event_match=event_match, webhook_secret_hash=secret_hash)
    if not result.get("ok"):
        return result
    if secret is not None:
        result["webhook_secret"] = secret
    return result


def get_trigger(db: Database, task_id: int) -> dict | None:
    return scheduler.get_task(db, task_id)


def get_trigger_by_webhook_path(db: Database, path: str) -> dict | None:
    """The enabled webhook trigger for this hook path (a _public
    row). None when no enabled webhook trigger owns the path."""
    for candidate in db.query(
            "SELECT * FROM scheduled_tasks WHERE trigger_kind = 'webhook' "
            "AND enabled = 1 ORDER BY id ASC"):
        try:
            match = json.loads(
                candidate["event_match_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(match, dict) and match.get("path") == path:
            return scheduler._public(candidate)
    return None


# --- event log (the seen-set + run history) ------------------------------------

def record_event(db: Database, *, trigger_id: int, source: str,
                 external_id: str, detail: str = "",
                 run_status: str = "") -> dict:
    now = _now_iso()
    db.execute(
        "INSERT INTO trigger_events (trigger_id, source, external_id, "
        "detail, seen_at, run_status) VALUES (?, ?, ?, ?, ?, ?)",
        (trigger_id, source, external_id, detail[:500], now, run_status))
    row = db.query_one(
        "SELECT * FROM trigger_events ORDER BY id DESC LIMIT 1")
    return _public_event(row)


def _seen(db: Database, trigger_id: int, source: str,
          external_id: str) -> bool:
    row = db.query_one(
        "SELECT id FROM trigger_events WHERE trigger_id = ? "
        "AND source = ? AND external_id = ? LIMIT 1",
        (trigger_id, source, external_id))
    return row is not None


def list_events(db: Database, trigger_id: int | None = None,
                limit: int = 50) -> list[dict]:
    if trigger_id is not None:
        rows = db.query(
            "SELECT * FROM trigger_events WHERE trigger_id = ? "
            "ORDER BY seen_at DESC, id DESC LIMIT ?",
            (trigger_id, max(1, min(200, limit))))
    else:
        rows = db.query(
            "SELECT * FROM trigger_events "
            "ORDER BY seen_at DESC, id DESC LIMIT ?",
            (max(1, min(200, limit)),))
    return [_public_event(r) for r in rows]


def undo_last_run(db: Database, task_id: int) -> dict:
    """Undo a trigger's last firing: dismiss its latest pending
    draft — the output waits no longer, and anything the run held
    (never sent) dies with it. It does not unsend anything,
    because nothing was ever sent."""
    task = scheduler.get_task(db, task_id)
    if task is None:
        return {"ok": False, "error": f"task {task_id} not found"}
    pending = scheduler.list_drafts(db, status="pending",
                                    task_id=task_id)
    if not pending:
        return {"ok": False,
                "error": "nothing to undo — the last run left no "
                         "pending draft"}
    draft = pending[0]
    result = scheduler.dismiss_draft(db, draft["id"])
    if not result.get("ok"):
        return result
    audit.log_event(db, actor="user", kind="trigger", action="undo",
                    target=task["name"],
                    detail=f"draft={draft['id']}", status="ok")
    return result


# --- firing ---------------------------------------------------------------------

async def _run_trigger(db: Database, settings, adapter, task: dict,
                       skill_registry, event_note: str) -> dict:
    """Run one trigger with the event appended to its instruction —
    the run needs to know what fired it. The standing approval and
    the never-publish gate are scheduler.run_task's, unchanged."""
    fired = dict(task)
    fired["instruction"] = (
        f"{task['instruction']}\n\nWhat fired this trigger: "
        f"{event_note[:_EVENT_CONTEXT_CAP]}")
    return await scheduler.run_task(
        db, settings, adapter, fired, skill_registry=skill_registry,
        actor="trigger")


async def poll_gmail_triggers(db: Database, settings, adapter,
                              skill_registry=None,
                              service=None) -> list[dict]:
    """One Gmail sweep: for every enabled gmail trigger, look for
    new matching mail and fire the trigger for each. Returns the
    firings ([{trigger_id, message_id, status}]). Silent no-op
    when there is nothing to poll or Gmail is not connected."""
    triggers = [t for t in scheduler.list_tasks(db)
                if t["trigger_kind"] == "gmail" and t["enabled"]]
    if not triggers:
        return []
    service = service or gmail.get_service(settings, db)
    fired: list[dict] = []
    for trigger in triggers:
        match = trigger["event_match"]
        query = "in:inbox"
        sender = (match.get("from_contains") or "").strip()
        if sender:
            query = f"from:{sender}"
        found = service.search(query, max_results=25)
        if not found.get("ok"):
            continue
        count = 0
        for message in found.get("messages") or []:
            message_id = message.get("id", "")
            if not message_id or count >= MAX_FIRINGS_PER_POLL:
                continue
            if _seen(db, trigger["id"], "gmail", message_id):
                continue
            if not match_gmail_message(match, message):
                continue
            # Record FIRST: the event log is the seen-set, so a
            # failed run still never re-fires the same email.
            detail = (f"{message.get('from', '')} — "
                      f"{message.get('subject', '')}")
            record_event(db, trigger_id=trigger["id"], source="gmail",
                         external_id=message_id, detail=detail,
                         run_status="running")
            note = (f"an email arrived from {message.get('from', '')} "
                    f"with subject '{message.get('subject', '')}'. "
                    f"Snippet: {message.get('snippet', '')}")
            result = await _run_trigger(
                db, settings, adapter, trigger, skill_registry, note)
            status = result.get("status", "ok")
            db.execute(
                "UPDATE trigger_events SET run_status = ? "
                "WHERE trigger_id = ? AND source = 'gmail' "
                "AND external_id = ?",
                (status, trigger["id"], message_id))
            fired.append({"trigger_id": trigger["id"],
                          "message_id": message_id, "status": status})
            count += 1
    return fired


async def fire_webhook_trigger(db: Database, settings, adapter, task: dict,
                               skill_registry, payload) -> dict:
    """Fire one webhook trigger: record the event, then run it with
    the payload appended to the instruction."""
    try:
        body = json.dumps(payload, default=str)
    except (TypeError, ValueError):
        body = str(payload)
    external_id = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    record_event(db, trigger_id=task["id"], source="webhook",
                 external_id=external_id,
                 detail=f"hook /{task['event_match'].get('path', '')}",
                 run_status="running")
    result = await _run_trigger(
        db, settings, adapter, task, skill_registry,
        f"a webhook call to /{task['event_match'].get('path', '')} "
        f"with this body: {body[:_EVENT_CONTEXT_CAP]}")
    status = result.get("status", "ok")
    db.execute(
        "UPDATE trigger_events SET run_status = ? "
        "WHERE trigger_id = ? AND source = 'webhook' "
        "AND external_id = ?",
        (status, task["id"], external_id))
    return result


# --- background loop (same P0 single-loop guard as scheduler.py) -------------------

async def gmail_poll_loop(app, poll_seconds: int = 900) -> None:
    """Every poll interval, sweep Gmail for trigger mail. Started
    by the app lifespan only when the scheduler is enabled. A
    failed sweep never kills the loop — the next interval tries
    again, and the failure is silent (there is nothing to show:
    no gmail trigger, or Gmail not connected, is the normal case
    on a fresh install)."""
    while True:
        try:
            await poll_gmail_triggers(
                app.state.db, app.state.settings, app.state.adapter,
                skill_registry=app.state.skills)
        except asyncio.CancelledError:
            raise
        except (sqlite3.Error, IndexError, AttributeError):
            pass
        await asyncio.sleep(poll_seconds)


_LOOP_TASK = None


def start_gmail_poll_loop(app, poll_seconds: int = 900):
    """Start the loop once; return the running task when one already
    exists in this process (a second caller shares it)."""
    global _LOOP_TASK
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return _LOOP_TASK
    _LOOP_TASK = asyncio.create_task(
        gmail_poll_loop(app, poll_seconds=poll_seconds))
    return _LOOP_TASK


def stop_gmail_poll_loop(task) -> None:
    """Cancel the loop task the lifespan started, and clear the
    process guard — but only when the task being stopped IS the
    recorded one."""
    global _LOOP_TASK
    if task is not None:
        task.cancel()
    if _LOOP_TASK is task:
        _LOOP_TASK = None
