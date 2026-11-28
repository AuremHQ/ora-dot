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

Schedules, kept simple on purpose:
- daily "HH:MM" — once a day, at that time, when it has not run today.
- interval N — every N minutes since the last run (or at once when it
  has never run).
"""

import asyncio
from datetime import datetime, time as dtime, timedelta, timezone

from . import agent, audit
from .database import Database
from .gates import Gate


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def _parse_daily(value: str) -> dtime | None:
    try:
        hh, mm = value.strip().split(":")
        return dtime(int(hh), int(mm))
    except (ValueError, AttributeError):
        return None


def _public(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "instruction": row["instruction"],
        "schedule_kind": row["schedule_kind"],
        "schedule_value": row["schedule_value"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "last_run_at": row["last_run_at"],
        "last_status": row["last_status"],
        "last_detail": row["last_detail"],
    }


def create_task(db: Database, *, name: str, instruction: str,
                schedule_kind: str, schedule_value: str) -> dict:
    """Create a scheduled task. Creating it IS the one-time approval:
    the caller (UI form, chat) showed the user the full definition
    first. The task is stored approved-standing from here on."""
    name = (name or "").strip()
    instruction = (instruction or "").strip()
    if not name:
        return {"ok": False, "error": "a task needs a name"}
    if not instruction:
        return {"ok": False, "error": "a task needs an instruction"}
    if schedule_kind == "daily":
        if _parse_daily(schedule_value) is None:
            return {"ok": False,
                    "error": "daily needs a time like 09:00"}
    elif schedule_kind == "interval":
        try:
            minutes = int(schedule_value)
            if minutes < 1:
                raise ValueError
        except (TypeError, ValueError):
            return {"ok": False,
                    "error": "interval needs whole minutes (1 or more)"}
    else:
        return {"ok": False,
                "error": "schedule_kind must be 'daily' or 'interval'"}
    now = _iso(_now())
    db.execute(
        "INSERT INTO scheduled_tasks (name, instruction, schedule_kind, "
        "schedule_value, enabled, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 1, ?, ?)",
        (name, instruction, schedule_kind, str(schedule_value), now, now))
    row = db.query_one(
        "SELECT * FROM scheduled_tasks ORDER BY id DESC LIMIT 1")
    audit.log_event(db, actor="user", kind="schedule", action="create",
                    target=name,
                    detail=f"{schedule_kind} {schedule_value}",
                    status="ok")
    return {"ok": True, "task": _public(row)}


def list_tasks(db: Database) -> list[dict]:
    rows = db.query("SELECT * FROM scheduled_tasks ORDER BY id ASC")
    return [_public(r) for r in rows]


def get_task(db: Database, task_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM scheduled_tasks WHERE id = ?",
                       (task_id,))
    return _public(row) if row else None


def update_task(db: Database, task_id: int, *, name=None, instruction=None,
                schedule_kind=None, schedule_value=None,
                enabled=None) -> dict:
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
    if kind == "daily" and _parse_daily(value) is None:
        return {"ok": False, "error": "daily needs a time like 09:00"}
    if kind == "interval":
        try:
            if int(value) < 1:
                raise ValueError
        except (TypeError, ValueError):
            return {"ok": False,
                    "error": "interval needs whole minutes (1 or more)"}
    if schedule_kind is not None:
        updates["schedule_kind"] = schedule_kind
    if schedule_value is not None:
        updates["schedule_value"] = str(schedule_value)
    if enabled is not None:
        updates["enabled"] = 1 if enabled else 0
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


def is_due(row, now: datetime | None = None) -> bool:
    """Is this task due right now? Disabled tasks are never due."""
    if not row["enabled"]:
        return False
    now = now or _now()
    last = None
    if row["last_run_at"]:
        try:
            last = datetime.fromisoformat(row["last_run_at"])
        except ValueError:
            last = None
    if row["schedule_kind"] == "daily":
        at = _parse_daily(row["schedule_value"])
        if at is None:
            return False
        due_today = datetime.combine(now.date(), at, tzinfo=timezone.utc)
        if now < due_today:
            return False
        if last is not None and last.date() >= now.date():
            return False
        return True
    if row["schedule_kind"] == "interval":
        try:
            minutes = int(row["schedule_value"])
        except (TypeError, ValueError):
            return False
        if last is None:
            return True
        return now - last >= timedelta(minutes=minutes)
    return False


def due_tasks(db: Database, now: datetime | None = None) -> list[dict]:
    rows = db.query("SELECT * FROM scheduled_tasks ORDER BY id ASC")
    return [_public(r) for r in rows if is_due(r, now)]


async def run_task(db: Database, settings, adapter, task: dict,
                   skill_registry=None, actor: str = "schedule") -> dict:
    """Run one scheduled task, silently: the standing approval means
    zero prompts. The instruction is the user's own words; the agent
    loop runs with a schedule gate, so mutating tools execute without
    approval cards. Returns the agent result."""
    task_id = task["id"]
    try:
        result = await agent.run_chat_async(
            db, settings, adapter, task["instruction"],
            skill_registry=skill_registry, actor=actor,
            gate=Gate.schedule(task_id),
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
        try:
            from .notifications import notify

            notify(db, "task",
                   f"Scheduled task finished: {task['name']}",
                   f"Status: {status}. {detail}",
                   os_eligible=True, long_task=True,
                   job_key=f"task:{task_id}")
        except Exception:
            pass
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
        except Exception:
            # A failed sweep must never kill the loop — the next
            # minute tries again, and the failure is in the audit log
            # via run_task. Nothing here may raise.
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
