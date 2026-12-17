"""Fix Bot event store (Lane 2 minimal compatible version).

NOTE: Lane 1 owns the real fix bot; its fix_bot.py wins at merge.
This in-memory bounded version exists only so the status API and
the chat card work standalone in this tree. Same contract:

  record(tool, title, step, status, detail) -> event dict
  update(event_id, status=..., step=..., detail=...) -> event|None
  recent(limit) -> [event, ...] newest first
  clear() -> None (tests)

Event: {id, ts, tool, title, step, status, detail}
status in caught|fixing|retrying|fixed|could_not_fix|needs_approval
"""

import threading
import time
import uuid

STATUSES = ("caught", "fixing", "retrying", "fixed",
            "could_not_fix", "needs_approval")
MAX_EVENTS = 50
_MAX_FIELD = 500

_lock = threading.Lock()
_events: list[dict] = []


def _clean(value) -> str:
    return str(value or "")[:_MAX_FIELD]


def record(tool="", title="", step="", status="caught",
           detail="", **_extra) -> dict:
    if status not in STATUSES:
        status = "caught"
    event = {
        "id": uuid.uuid4().hex[:12],
        "ts": time.time(),
        "tool": _clean(tool),
        "title": _clean(title),
        "step": _clean(step),
        "status": status,
        "detail": _clean(detail),
    }
    with _lock:
        _events.append(event)
        del _events[:-MAX_EVENTS]
    return dict(event)


def update(event_id, status=None, step=None, detail=None,
           title=None, **_extra):
    with _lock:
        for event in _events:
            if event["id"] == event_id:
                if status in STATUSES:
                    event["status"] = status
                if step is not None:
                    event["step"] = _clean(step)
                if detail is not None:
                    event["detail"] = _clean(detail)
                if title is not None:
                    event["title"] = _clean(title)
                event["ts"] = time.time()
                return dict(event)
    return None


def recent(limit=10) -> list[dict]:
    try:
        limit = max(0, min(int(limit), MAX_EVENTS))
    except (TypeError, ValueError):
        limit = 10
    with _lock:
        return [dict(e) for e in reversed(_events[-limit:])] \
            if limit else []


def clear() -> None:
    with _lock:
        _events.clear()
