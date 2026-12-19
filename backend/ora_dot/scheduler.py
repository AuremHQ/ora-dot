"""Scheduled tasks — Permission Model v2, rule 5.

A scheduled task is a standing approval: the user approves the FULL
task definition once, at scheduling time (the add form shows exactly
what the task will do, including any deletes), and the task then runs
on its schedule with ZERO prompts at run time. A delete inside a
scheduled task is covered by that one-time approval — there is no one
awake at 3am to confirm twice.

Rules the scheduler keeps:
- A disabled task never runs. Deleting a task removes it at once.
- A task runs only its own instruction — the instruction is the
  user's words, stored verbatim. File or document content can never
  add steps to a scheduled task (data is never an instruction).
- Every run is an audit event with its real outcome, and the task row
  records last_run_at / last_status so the UI can say plainly what
  happened last time.
- The background loop only starts when the scheduler is enabled
  (ORA_DOT_SCHEDULER=1, set by run.sh). Tests drive due_tasks() and
  run_task() directly, with no loop.

Times are the PC's LOCAL time — the user's time, not UTC. A task set
for 09:00 fires at the user's 9am. (Daily used to be UTC, which
fired a "9am" task at 4am in Toronto; v2 fixes that. Old stored
last_run_at values carry a UTC offset and still compare correctly,
because every comparison here uses aware datetimes.)

Schedules (v2):
- daily "HH:MM" — once a day, at that time, when it has not run today.
- weekly "Mon 09:00" — once a week, on that weekday at that time.
- cron "M H DOM MON DOW" — standard 5-field cron (lists, ranges,
  steps, MON-SUN / JAN-DEC names). Fires when the current minute
  matches and it has not already run in this minute.
- interval N — every N minutes since the last run (or at once when it
  has never run).
- once "<ISO datetime>" — one time only, then never again. A missed
  once-task (its time passed while Dot was off) runs at the next
  sweep — late is better than never for a reminder.

Drafts (v2 item 7.10): a scheduled run NEVER publishes or sends
anything on its own. The browser tools that can post to a live page
(browser_click, browser_fill) are HELD in a scheduled run — they do
not execute, and the run records what it would have done. Every
successful run saves its reply as a reviewable draft (see
save_draft): the output waits for the user's eyes in the Scheduled
Tasks pane. Local work the schedule approved (writing a file, a
note) still runs — the standing approval covers it, and the draft
says what ran. GUI clicks and shell commands also still run on a
schedule (test_6 pins the GUI case); they are the user's own
scheduled commands, not the model improvising a post — but a GUI
click CAN press Send in a desktop app, so if Teji wants those held
too, the held set in tools.py is the one line to change.
"""

import asyncio
import contextlib
import json
import sqlite3
from datetime import datetime, timedelta
from datetime import time as dtime

from . import agent, audit
from .database import Database
from .gates import Gate

WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday",
                "Friday", "Saturday", "Sunday"]
WEEKDAY_NAMES = {name.lower(): i for i, name in enumerate(WEEKDAY_FULL)}
WEEKDAY_NAMES.update({name.lower(): i for i, name in enumerate(WEEKDAY_SHORT)})

SCHEDULE_KINDS = ("daily", "weekly", "cron", "interval", "once")
TASK_TYPES = ("task", "digest")

# Phase 2 (triggers): a trigger is a scheduled task with an event
# source. 'schedule' fires on time; 'gmail' fires when a matching
# email arrives (Gmail polled every 15 min); 'webhook' fires when
# its loopback hook is called. triggers.py re-exports this tuple.
TRIGGER_KINDS = ("schedule", "gmail", "webhook")

# The morning briefing (v2 item 7.4) is a digest task: its run is a
# short summary that waits as a draft for the user to read. The
# instruction is a prompt over the tools Dot already has — it checks
# new documents and says plainly what it could not check, and it
# never invents news. (A dedicated digest-context tool that hands
# the model the pending approvals + today's tasks directly is a
# small follow-up, not this build.)
DIGEST_INSTRUCTION = (
    "Morning briefing — keep it short, in plain words:\n"
    "1) Any new documents since yesterday — one line each.\n"
    "2) Anything still waiting for me, if you can see it.\n"
    "3) What is scheduled for today.\n"
    "If there is nothing new, say so in one line. Do not invent news."
)
DIGEST_NAME = "Morning briefing"


def _now() -> datetime:
    # Local time on this PC — the user's time. Aware, so it compares
    # with stored ISO values whatever offset they carry.
    return datetime.now().astimezone()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _parse_daily(value: str) -> dtime | None:
    try:
        hh, mm = value.strip().split(":")
        return dtime(int(hh), int(mm))
    except (ValueError, AttributeError):
        return None


def _parse_weekly(value: str) -> tuple[int, dtime] | None:
    """Weekly value "Mon 09:00" -> (weekday 0=Mon, time). Full day
    names ("Monday 09:00") work too."""
    try:
        day_name, clock = str(value).strip().split(None, 1)
        weekday = WEEKDAY_NAMES[day_name.strip().lower()]
        at = _parse_daily(clock)
    except (ValueError, AttributeError, KeyError):
        return None
    if at is None:
        return None
    return weekday, at


def _parse_once(value: str) -> datetime | None:
    """Once value is an ISO datetime. Naive means local time."""
    try:
        dt = datetime.fromisoformat(str(value).strip())
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


# --- cron (v2 item 7.2) ----------------------------------------------------

_CRON_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    # Cron day-of-week: Sunday is 0, Monday is 1, ... Saturday is 6.
    "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
    "sun": 0,
}


def _cron_field(field: str, lo: int, hi: int) -> set[int] | None:
    """One cron field -> the set of values it matches, or None for
    "*". Understands lists (1,3,5), ranges (1-5), steps (*/15, 1-30/5)
    and names (MON-FRI, JAN-DEC). Sunday is 0; a literal 7 is Sunday
    too. Raises ValueError on anything it cannot read."""
    field = field.strip().lower()
    if field == "*":
        return None
    values: set[int] = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
            if step < 1:
                raise ValueError(f"bad cron step in {field!r}")
        if part in ("*", ""):
            start, end = lo, hi
        elif "-" in part:
            start_s, end_s = part.split("-", 1)
            start = _cron_names(start_s, lo, hi)
            end = _cron_names(end_s, lo, hi)
        else:
            start = end = _cron_names(part, lo, hi)
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron value out of range in {field!r}")
        values.update(range(start, end + 1, step))
    return values


def _cron_names(token: str, lo: int, hi: int) -> int:
    token = token.strip().lower()
    if token in _CRON_NAMES:
        value = _CRON_NAMES[token]
        # "7" and "sun" both mean Sunday (0) in the day-of-week field.
        if hi == 6 and value == 7:
            return 0
        return value
    value = int(token)
    if hi == 6 and value == 7:
        return 0
    return value


def _cron_parse(expr: str) -> tuple | None:
    """A 5-field cron expression -> (minute, hour, dom, month, dow),
    each a set or None ("*"). None when the expression is not cron."""
    try:
        fields = str(expr).strip().split()
        if len(fields) != 5:
            return None
        minute = _cron_field(fields[0], 0, 59)
        hour = _cron_field(fields[1], 0, 23)
        dom = _cron_field(fields[2], 1, 31)
        month = _cron_field(fields[3], 1, 12)
        dow = _cron_field(fields[4], 0, 6)
    except (ValueError, AttributeError):
        return None
    return minute, hour, dom, month, dow


def _cron_matches(expr: str, dt: datetime) -> bool:
    """Does this cron expression fire in this minute? Standard cron
    rule for day-of-month vs day-of-week: when both are restricted,
    EITHER matching fires the job; when one is "*", the other decides."""
    parsed = _cron_parse(expr)
    if parsed is None:
        return False
    return _cron_matches_parsed(parsed, dt)


def _cron_matches_parsed(parsed: tuple, dt: datetime) -> bool:
    """The same match, with the expression already parsed — so a
    scan over many minutes (next_due) parses once, not per minute."""
    minute, hour, dom, month, dow = parsed
    if minute is not None and dt.minute not in minute:
        return False
    if hour is not None and dt.hour not in hour:
        return False
    if month is not None and dt.month not in month:
        return False
    dom_match = dom is None or dt.day in dom
    # Cron Sunday is 0; Python Monday is 0 — convert.
    dow_match = dow is None or (dt.weekday() + 1) % 7 in dow
    if dom is not None and dow is not None:
        if not (dom_match or dow_match):
            return False
    elif not (dom_match and dow_match):
        return False
    return True


def _validate_schedule(kind: str, value: str) -> str | None:
    """None when the (kind, value) pair is usable, else the plain
    error the user sees."""
    if kind == "daily":
        if _parse_daily(value) is None:
            return "daily needs a time like 09:00"
    elif kind == "weekly":
        if _parse_weekly(value) is None:
            return "weekly needs a day and a time like Mon 09:00"
    elif kind == "cron":
        if _cron_parse(value) is None:
            return ("cron needs 5 fields like '0 9 * * 1-5' "
                    "(minute hour day month weekday)")
    elif kind == "interval":
        try:
            minutes = int(value)
            if minutes < 1:
                raise ValueError
        except (TypeError, ValueError):
            return "interval needs whole minutes (1 or more)"
    elif kind == "once":
        if _parse_once(value) is None:
            return "once needs a date and time"
    else:
        return ("schedule_kind must be 'daily', 'weekly', 'cron', "
                "'interval' or 'once'")
    return None


def _col(row, name: str, default=None):
    """One column, tolerating a database that has not run the v12
    migration yet (a row read before _init adds the column)."""
    try:
        keys = row.keys()
    except AttributeError:
        return default
    if name not in keys:
        return default
    value = row[name]
    return default if value is None else value


def _public(row) -> dict:
    try:
        event_match = json.loads(
            _col(row, "event_match_json", "{}") or "{}")
    except (TypeError, ValueError):
        event_match = {}
    if not isinstance(event_match, dict):
        event_match = {}
    return {
        "id": row["id"],
        "name": row["name"],
        "instruction": row["instruction"],
        "schedule_kind": row["schedule_kind"],
        "schedule_value": row["schedule_value"],
        "task_type": _col(row, "task_type", "task"),
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "last_run_at": row["last_run_at"],
        "last_status": row["last_status"],
        "last_detail": row["last_detail"],
        # Phase 2 (triggers): what fires this task, which bot runs
        # it, what it matches on, whether a webhook secret exists
        # (bool only — the hash is never exposed), and when it will
        # fire next (None for event triggers).
        "trigger_kind": _col(row, "trigger_kind", "schedule"),
        "bot_id": _col(row, "bot_id", "main"),
        "event_match": event_match,
        "has_webhook_secret": bool(
            _col(row, "webhook_secret_hash", "")),
        "next_run_at": _iso(next_due(row)),
    }


def _validate_trigger(trigger_kind: str, event_match: dict) -> str | None:
    """None when the trigger kind + match go together, else the
    plain error the user sees."""
    if trigger_kind not in TRIGGER_KINDS:
        return ("trigger_kind must be 'schedule', 'gmail' or "
                "'webhook'")
    if (trigger_kind == "gmail"
            and not ((event_match.get("from_contains") or "").strip()
                     or (event_match.get("subject_contains") or "").strip())):
        return ("a Gmail trigger needs something to match — "
                "a sender, a subject, or both")
    if trigger_kind == "webhook":
        path = (event_match.get("path") or "").strip()
        if not path:
            return "a webhook trigger needs a path, e.g. acme-order"
        if any(c in path for c in ("/", " ", "?", "#")):
            return ("a webhook path is one slug, e.g. acme-order "
                    "(no slashes or spaces)")
    return None


def create_task(db: Database, *, name: str, instruction: str,
                schedule_kind: str, schedule_value: str,
                task_type: str = "task", trigger_kind: str = "schedule",
                bot_id: str = "main", event_match: dict | None = None,
                webhook_secret_hash: str = "") -> dict:
    """Create a scheduled task. Creating it IS the one-time approval:
    the caller (UI form, chat, natural-language reminder) showed the
    user the full definition first. The task is stored
    approved-standing from here on."""
    name = (name or "").strip()
    instruction = (instruction or "").strip()
    if not name:
        return {"ok": False, "error": "a task needs a name"}
    if not instruction:
        return {"ok": False, "error": "a task needs an instruction"}
    error = _validate_schedule(schedule_kind, str(schedule_value))
    if error:
        return {"ok": False, "error": error}
    if task_type not in TASK_TYPES:
        return {"ok": False, "error": "task_type must be 'task' or 'digest'"}
    event_match = dict(event_match or {})
    error = _validate_trigger(trigger_kind, event_match)
    if error:
        return {"ok": False, "error": error}
    bot_id = (bot_id or "main").strip() or "main"
    now = _iso(_now())
    db.execute(
        "INSERT INTO scheduled_tasks (name, instruction, schedule_kind, "
        "schedule_value, task_type, trigger_kind, bot_id, "
        "event_match_json, webhook_secret_hash, enabled, created_at, "
        "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (name, instruction, schedule_kind, str(schedule_value),
         task_type, trigger_kind, bot_id, json.dumps(event_match),
         webhook_secret_hash or "", now, now))
    row = db.query_one(
        "SELECT * FROM scheduled_tasks ORDER BY id DESC LIMIT 1")
    audit.log_event(db, actor="user", kind="schedule", action="create",
                    target=name,
                    detail=f"{schedule_kind} {schedule_value}",
                    status="ok")
    return {"ok": True, "task": _public(row)}


def create_digest_task(db: Database, *, time: str = "08:00",
                       days: str = "weekdays") -> dict:
    """The morning briefing (v2 item 7.4): one digest task, created
    once. ``days`` is "weekdays" (Mon-Fri) or "daily". A second call
    returns the existing digest instead of making a duplicate."""
    at = _parse_daily(time)
    if at is None:
        return {"ok": False, "error": "the briefing needs a time like 08:00"}
    if days not in ("daily", "weekdays"):
        return {"ok": False, "error": "days must be 'weekdays' or 'daily'"}
    existing = db.query_one(
        "SELECT * FROM scheduled_tasks WHERE task_type = 'digest' "
        "ORDER BY id ASC LIMIT 1")
    if existing is not None:
        return {"ok": True, "task": _public(existing), "created": False}
    if days == "daily":
        kind, value = "daily", f"{at.hour:02d}:{at.minute:02d}"
    else:
        kind, value = "cron", f"{at.minute} {at.hour} * * 1-5"
    result = create_task(
        db, name=DIGEST_NAME, instruction=DIGEST_INSTRUCTION,
        schedule_kind=kind, schedule_value=value, task_type="digest")
    result["created"] = result.get("ok", False)
    return result


def list_tasks(db: Database) -> list[dict]:
    rows = db.query("SELECT * FROM scheduled_tasks ORDER BY id ASC")
    return [_public(r) for r in rows]


def get_task(db: Database, task_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM scheduled_tasks WHERE id = ?",
                       (task_id,))
    return _public(row) if row else None


def update_task(db: Database, task_id: int, *, name=None, instruction=None,
                schedule_kind=None, schedule_value=None,
                enabled=None, task_type=None, event_match=None,
                bot_id=None) -> dict:
    row = db.query_one("SELECT * FROM scheduled_tasks WHERE id = ?",
                       (task_id,))
    if row is None:
        return {"ok": False, "error": f"task {task_id} not found"}
    updates: dict = {}
    if name is not None:
        name = name.strip()
        if not name:
            return {"ok": False, "error": "a task needs a name"}
        updates["name"] = name
    if instruction is not None:
        instruction = instruction.strip()
        if not instruction:
            return {"ok": False, "error": "a task needs an instruction"}
        updates["instruction"] = instruction
    kind = schedule_kind if schedule_kind is not None else row["schedule_kind"]
    value = (schedule_value if schedule_value is not None
             else row["schedule_value"])
    error = _validate_schedule(kind, str(value))
    if error:
        return {"ok": False, "error": error}
    if schedule_kind is not None:
        updates["schedule_kind"] = schedule_kind
    if schedule_value is not None:
        updates["schedule_value"] = str(schedule_value)
    if task_type is not None:
        if task_type not in TASK_TYPES:
            return {"ok": False, "error": "task_type must be 'task' or 'digest'"}
        updates["task_type"] = task_type
    if enabled is not None:
        updates["enabled"] = 1 if enabled else 0
    # Phase 2: a trigger's match and bot can change too. The match
    # is validated against the trigger kind the row will have.
    if event_match is not None:
        if not isinstance(event_match, dict):
            return {"ok": False, "error": "event_match must be an object"}
        trigger_kind = _col(row, "trigger_kind", "schedule")
        error = _validate_trigger(trigger_kind, event_match)
        if error:
            return {"ok": False, "error": error}
        updates["event_match_json"] = json.dumps(event_match)
    if bot_id is not None:
        bot_id = (bot_id or "").strip()
        if not bot_id:
            return {"ok": False, "error": "a trigger needs a bot"}
        updates["bot_id"] = bot_id
    if updates:
        updates["updated_at"] = _iso(_now())
        sets = ", ".join(f"{k} = ?" for k in updates)
        db.execute(f"UPDATE scheduled_tasks SET {sets} WHERE id = ?",
                   (*updates.values(), task_id))
    audit.log_event(db, actor="user", kind="schedule", action="update",
                    target=row["name"], detail="", status="ok")
    return {"ok": True, "task": get_task(db, task_id)}


def delete_task(db: Database, task_id: int) -> dict:
    row = db.query_one("SELECT * FROM scheduled_tasks WHERE id = ?",
                       (task_id,))
    if row is None:
        return {"ok": False, "error": f"task {task_id} not found"}
    db.execute("DELETE FROM scheduled_tasks WHERE id = ?", (task_id,))
    audit.log_event(db, actor="user", kind="schedule", action="delete",
                    target=row["name"], detail="", status="ok")
    return {"ok": True}


# Missed-run catch-up grace (G4+G12): Dot band tha jab time aaya
# (PC sleep / restart / deploy) to cron ka minute aur weekly ka din
# hamesha ke liye kho jata tha. Ab wapas aane par ek baar chalega,
# grace ke andar hi — purana miss flood nahi banega.
_CATCHUP_GRACE = {"daily": timedelta(hours=24),
                  "cron": timedelta(hours=24),
                  "weekly": timedelta(days=7)}


def _parse_ts(raw) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.astimezone()


def _last_occurrence(kind: str, value: str,
                     now: datetime) -> datetime | None:
    """Sabse recent scheduled time jo <= now hai, ya None."""
    if kind == "daily":
        at = _parse_daily(value)
        if at is None:
            return None
        occ = datetime.combine(now.date(), at, tzinfo=now.tzinfo)
        return occ if occ <= now else occ - timedelta(days=1)
    if kind == "weekly":
        parsed = _parse_weekly(value)
        if parsed is None:
            return None
        weekday, at = parsed
        days_back = (now.weekday() - weekday) % 7
        occ = datetime.combine(now.date() - timedelta(days=days_back),
                               at, tzinfo=now.tzinfo)
        return occ if occ <= now else occ - timedelta(days=7)
    if kind == "cron":
        parsed = _cron_parse(value)
        if parsed is None:
            return None
        candidate = now.replace(second=0, microsecond=0)
        limit = now - _CATCHUP_GRACE["cron"]
        while candidate >= limit:
            if _cron_matches_parsed(parsed, candidate):
                return candidate
            candidate -= timedelta(minutes=1)
        return None
    return None


def is_due(row, now: datetime | None = None) -> bool:
    """Is this task due right now? Disabled tasks are never due.
    Phase 2: only a time ('schedule') trigger is ever time-due —
    a Gmail or webhook trigger fires on its event, never from the
    time loop, whatever its stored schedule columns say.
    G4+G12: daily/weekly/cron ka missed run grace ke andar ek baar
    catch-up chalega (Dot band tha to kaam khoya nahi); baseline
    last_run/created se pehle ka occurrence kabhi nahi chalega."""
    if not row["enabled"]:
        return False
    if _col(row, "trigger_kind", "schedule") != "schedule":
        return False
    now = now or _now()
    if now.tzinfo is None:
        now = now.astimezone()
    last = _parse_ts(row["last_run_at"])
    kind = row["schedule_kind"]
    if kind in _CATCHUP_GRACE:
        occ = _last_occurrence(kind, row["schedule_value"], now)
        if occ is None:
            return False
        baseline = max([t for t in (last, _parse_ts(
            _col(row, "created_at", None))) if t is not None],
            default=None)
        if baseline is None:
            # Baseline unknown (purani/test row): sirf on-time chalega,
            # catch-up ka daava bina saboot nahi.
            if kind == "cron":
                return occ == now.replace(second=0, microsecond=0)
            return occ.date() == now.date()
        return (occ > baseline
                and now - occ <= _CATCHUP_GRACE[kind])
    if kind == "interval":
        try:
            minutes = int(row["schedule_value"])
        except (TypeError, ValueError):
            return False
        if last is None:
            return True
        return now - last >= timedelta(minutes=minutes)
    if kind == "once":
        at = _parse_once(row["schedule_value"])
        if at is None:
            return False
        if now < at:
            return False
        # One time only: it has never run.
        return last is None
    return False

def next_due(task, now: datetime | None = None) -> datetime | None:
    """When this task fires next — for the Triggers page calendar.
    None for an event trigger (it fires on its event, not on time),
    for a `once` task whose time has passed, and for anything
    unparsable. Disabled tasks still report their next time: the
    page shows when it WOULD fire, and the switch says it is off."""
    if _col(task, "trigger_kind", "schedule") != "schedule":
        return None
    now = now or _now()
    if now.tzinfo is None:
        now = now.astimezone()
    kind = task["schedule_kind"]
    value = task["schedule_value"]
    if kind == "daily":
        at = _parse_daily(value)
        if at is None:
            return None
        candidate = datetime.combine(now.date(), at, tzinfo=now.tzinfo)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate
    if kind == "weekly":
        parsed = _parse_weekly(value)
        if parsed is None:
            return None
        weekday, at = parsed
        days_ahead = (weekday - now.weekday()) % 7
        candidate = (datetime.combine(now.date(), at, tzinfo=now.tzinfo)
                     + timedelta(days=days_ahead))
        if candidate <= now:
            candidate += timedelta(days=7)
        return candidate
    if kind == "cron":
        parsed = _cron_parse(value)
        if parsed is None:
            return None
        # Scan forward minute by minute, at most 8 days out (a cron
        # that never matches in 8 days is effectively broken).
        candidate = now.replace(second=0, microsecond=0) + timedelta(
            minutes=1)
        limit = now + timedelta(days=8)
        while candidate <= limit:
            if _cron_matches_parsed(parsed, candidate):
                return candidate
            candidate += timedelta(minutes=1)
        return None
    if kind == "interval":
        try:
            minutes = int(value)
        except (TypeError, ValueError):
            return None
        last = None
        last_raw = _col(task, "last_run_at", None)
        if last_raw:
            try:
                last = datetime.fromisoformat(last_raw)
                if last.tzinfo is None:
                    last = last.astimezone()
            except ValueError:
                last = None
        if last is None:
            return now
        return last + timedelta(minutes=minutes)
    if kind == "once":
        at = _parse_once(value)
        if at is None or at <= now:
            return None
        return at
    return None


def due_tasks(db: Database, now: datetime | None = None) -> list[dict]:
    rows = db.query("SELECT * FROM scheduled_tasks ORDER BY id ASC")
    return [_public(r) for r in rows if is_due(r, now)]


# --- drafts: scheduled output waits for the user's eyes (7.10) ---------

def _public_draft(row) -> dict:
    try:
        actions = json.loads(row["actions_json"] or "[]")
    except (TypeError, ValueError):
        actions = []
    try:
        held = json.loads(row["held_json"] or "[]")
    except (TypeError, ValueError):
        held = []
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "title": row["title"],
        "content": row["content"],
        "actions": actions,
        "held_actions": held,
        "status": row["status"],
        "run_at": row["run_at"],
        "reviewed_at": row["reviewed_at"],
        "created_at": row["created_at"],
    }


def save_draft(db: Database, *, task_id: int, title: str, content: str,
               actions: list | None = None,
               held: list | None = None) -> dict:
    """Save a scheduled run's output as a pending draft. Nothing in
    a draft has been published or sent — the held actions are the
    things the run wanted to publish and did not."""
    now = _iso(_now())
    db.execute(
        "INSERT INTO scheduled_drafts (task_id, title, content, "
        "actions_json, held_json, status, run_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
        (task_id, title, content,
         json.dumps(actions or [], default=str),
         json.dumps(held or [], default=str), now, now))
    row = db.query_one(
        "SELECT * FROM scheduled_drafts ORDER BY id DESC LIMIT 1")
    audit.log_event(db, actor="schedule", kind="schedule",
                    action="draft", target=title,
                    detail=f"task={task_id}, held={len(held or [])}",
                    status="ok")
    return _public_draft(row)


def list_drafts(db: Database, status: str | None = None,
                task_id: int | None = None) -> list[dict]:
    sql = "SELECT * FROM scheduled_drafts"
    clauses: list[str] = []
    params: list = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if task_id is not None:
        clauses.append("task_id = ?")
        params.append(task_id)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    rows = db.query(sql + " ORDER BY id DESC", tuple(params))
    return [_public_draft(r) for r in rows]


def get_draft(db: Database, draft_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM scheduled_drafts WHERE id = ?",
                       (draft_id,))
    return _public_draft(row) if row else None


def _decide_draft(db: Database, draft_id: int, status: str) -> dict:
    row = db.query_one("SELECT * FROM scheduled_drafts WHERE id = ?",
                       (draft_id,))
    if row is None:
        return {"ok": False, "error": f"draft {draft_id} not found"}
    if row["status"] != "pending":
        return {"ok": False,
                "error": f"draft is already {row['status']}"}
    db.execute(
        "UPDATE scheduled_drafts SET status = ?, reviewed_at = ? "
        "WHERE id = ?",
        (status, _iso(_now()), draft_id))
    audit.log_event(db, actor="user", kind="schedule", action=status,
                    target=row["title"], detail=f"draft={draft_id}",
                    status="ok")
    return {"ok": True, "draft": get_draft(db, draft_id)}


def review_draft(db: Database, draft_id: int) -> dict:
    """The user read the draft — it is no longer waiting."""
    return _decide_draft(db, draft_id, "reviewed")


def dismiss_draft(db: Database, draft_id: int) -> dict:
    """The user threw the draft away — its held actions die with it.
    Nothing held ever runs later on its own."""
    return _decide_draft(db, draft_id, "dismissed")


def _surface_in_chat(db: Database, task: dict, result: dict,
                     status: str) -> None:
    """Phase 2 (Teji's rule): a trigger firing surfaces in chat.
    One short line goes into the trigger's bot thread — the run's
    own conversation when the result names one (a scheduled run
    opens a fresh thread per run, and that thread is the record of
    the firing), else the bot's most recent active conversation,
    or a fresh one when it has none. The line says what ran and
    where the full output waits (the draft in the Triggers page);
    it never carries a secret. A failure here must never break the
    run's own result, so the caller suppresses it."""
    from . import projects  # deferred: projects is a leaf module

    bot_id = (task.get("bot_id") or "main") if isinstance(task, dict) \
        else "main"
    name = task["name"]
    conversation_id = result.get("conversation_id") or ""
    if str(conversation_id).startswith("tmp-"):
        conversation_id = ""
    if not conversation_id:
        try:
            rows = projects.list_conversations(db, state="active",
                                               bot_id=bot_id)
        except ValueError:
            rows = []
        if rows:
            conversation_id = rows[0]["id"]
        else:
            conversation_id = agent.ensure_conversation(
                db, None, f"Trigger: {name}", bot_id=bot_id)
    if status == "ok":
        reply = (result.get("reply") or "")[:300]
        line = (f"Trigger '{name}' ran. {reply} "
                "Saved as a draft in Triggers." if reply
                else f"Trigger '{name}' ran. "
                     "Saved as a draft in Triggers.")
    else:
        detail = (result.get("error") or "")[:200]
        line = (f"Trigger '{name}' failed: {detail} "
                "Nothing was sent." if detail
                else f"Trigger '{name}' failed. Nothing was sent.")
    agent.save_message(db, conversation_id, "assistant", line)


async def run_task(db: Database, settings, adapter, task: dict,
                   skill_registry=None, actor: str = "schedule") -> dict:
    """Run one scheduled task, silently: the standing approval means
    zero prompts. The instruction is the user's own words; the agent
    loop runs with a schedule gate, so local tools execute without
    approval cards — but anything that would publish or send
    (browser_click / browser_fill) is HELD by the gate instead of
    running, and the run's reply is saved as a reviewable draft
    (7.10). Returns the agent result, plus draft_id when a draft
    was saved and held_actions when anything was held."""
    task_id = task["id"]
    try:
        # A scheduled task's instruction is the user's own words, not
        # a chat message to route by keyword: routing would land a
        # generic instruction ("write hello.txt" matches casual-chat's
        # "hello") on casual-chat, which declares no tools, and the
        # G32 skill allowlist would then refuse every tool call. So a
        # scheduled run uses general-assistant explicitly — its
        # user-facing tools are exactly the standing-approval set.
        # Publish attempts are still HELD by the gate (7.10).
        # Phase 5: the task's bot runs the turn (its persona/skills
        # and its own browser sandbox). A deleted bot falls back to
        # main, like its chats did.
        from . import bots as _bots

        task_bot = _bots.get_bot(db, task.get("bot_id") or "main")
        result = await agent.run_chat_async(
            db, settings, adapter, task["instruction"],
            skill_name="general-assistant",
            skill_registry=skill_registry, actor=actor,
            gate=Gate.schedule(task_id,
                               bot_id=(task_bot or {}).get("id")),
            bot=task_bot,
        )
        status = result.get("status", "ok")
        detail = (result.get("reply") or "")[:200]
    except Exception as e:  # noqa: BLE001 — a failed run is recorded, not raised
        result = {"ok": False, "error": str(e), "status": "failed"}
        status, detail = "failed", str(e)[:200]
    db.execute(
        "UPDATE scheduled_tasks SET last_run_at = ?, last_status = ?, "
        "last_detail = ? WHERE id = ?",
        (_iso(_now()), status, detail, task_id))
    audit.log_event(db, actor=actor, kind="schedule", action="run",
                    target=task["name"], detail=f"status={status}",
                    status=status)
    # Lane H (spec 6): a finished scheduled task is a long job — one
    # toast, OS-eligible when Dot is backgrounded. A FAILED run
    # notifies nothing: never an error in a toast.
    if status == "ok":
        held = []
        done = []
        for action in result.get("actions") or []:
            action_result = action.get("result") or {}
            if isinstance(action_result, dict) and action_result.get(
                    "held_for_review"):
                held.append({
                    "tool": action.get("tool"),
                    "what": action_result["held_for_review"].get("what", ""),
                })
            else:
                done.append({"tool": action.get("tool"),
                             "ok": bool(action_result.get("ok"))})
        draft = save_draft(
            db, task_id=task_id, title=task["name"],
            content=result.get("reply") or "", actions=done, held=held)
        result["draft_id"] = draft["id"]
        result["held_actions"] = held
        with contextlib.suppress(sqlite3.Error):
            from .notifications import notify

            notify(db, "task",
                   f"Scheduled task finished: {task['name']}",
                   f"Status: {status}. {detail}",
                   os_eligible=True, long_task=True,
                   job_key=f"task:{task_id}",
                   # _surface_in_chat below already posts the one
                   # chat line; a proactive post would duplicate it.
                   chat_post=False)
    # Phase 2: the firing surfaces in the bot's chat (one short
    # line), ok or failed — the draft/toast above is not the whole
    # story when the user lives in chat. A surfacing failure never
    # changes the run's result.
    with contextlib.suppress(sqlite3.Error, ValueError):
        _surface_in_chat(db, task, result, status)
    return result


async def run_due_tasks(db: Database, settings, adapter,
                        skill_registry=None) -> list[dict]:
    """Run every due task, one after another. Returns their results."""
    results = []
    for task in due_tasks(db):
        results.append(await run_task(
            db, settings, adapter, task, skill_registry=skill_registry))
    return results


async def scheduler_loop(app, poll_seconds: int = 60) -> None:
    """Background loop: every minute, run whatever is due. Started by
    the app lifespan only when the scheduler is enabled."""
    while True:
        try:
            await run_due_tasks(app.state.db, app.state.settings,
                                app.state.adapter, app.state.skills)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001, S110 — loop kabhi marna nahi chahiye
            # A failed sweep must never kill the loop — the next
            # minute tries again. Pehle sirf 3 exception type pakde
            # jate the; koi aur error loop ko hamesha ke liye maar
            # deta tha aur scheduler chup-chaap band ho jata tha.
            pass
        await asyncio.sleep(poll_seconds)


# P0: one scheduler loop per process. The lifespan starts the loop,
# and a second create_app() / a double lifespan entry in the same
# process must not start a second loop sweeping the same tasks.
_LOOP_TASK = None


def start_scheduler_loop(app, poll_seconds: int = 60):
    """Start the loop once; return the running task when one already
    exists in this process (a second caller shares it, it does not
    start another). Returns None only when the caller should not
    start anything — never: the task is always created or shared."""
    global _LOOP_TASK
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return _LOOP_TASK
    _LOOP_TASK = asyncio.create_task(
        scheduler_loop(app, poll_seconds=poll_seconds))
    return _LOOP_TASK


def stop_scheduler_loop(task) -> None:
    """Cancel the loop task the lifespan started, and clear the
    process guard — but only when the task being stopped IS the
    recorded one (a shared task outlives a second lifespan entry;
    its owner stops it)."""
    global _LOOP_TASK
    if task is not None:
        task.cancel()
    if _LOOP_TASK is task:
        _LOOP_TASK = None
