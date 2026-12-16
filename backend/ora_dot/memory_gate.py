"""Memory proposals go through the approval engine (Sidebar v3, chunk 3).

A PROPOSED memory item opens one pending approval (tool "memory_approve",
args {"item_id": n}, source "memory"). That makes it show up in the
Approvals pane and in its badge, like every other thing waiting on the
user. The user can decide it from the Approvals pane, the Memory pane or
the Memory chat card; whichever door is used, the other one is closed, so
an item can never be approved twice.

"memory_approve" is NOT a model tool: it is handled here, never through
tools.run_tool, so a model cannot name it.

Reject = the proposal is deleted and the audit log says "reject".
"""

import json

from . import audit, gates, memory
from .audit import now_iso
from .database import Database

TOOL = "memory_approve"
SOURCE = "memory"


def open_approval(db: Database, item: dict, settings=None) -> dict | None:
    """Open the pending approval for a PROPOSED item. No-op for an
    approved item or when one is already open."""
    if item.get("status") != "proposed":
        return None
    if _open_for(db, item["id"]) is not None:
        return None
    return gates.create_approval(
        db, tool=TOOL, args={"item_id": item["id"]},
        what=f"Remember: {item['key']}",
        why="Dot proposed this memory. It is not used until you approve.",
        files=[], kind="change", source=SOURCE, settings=settings)


def _open_for(db: Database, item_id: int):
    rows = db.query(
        "SELECT id, args_json FROM approvals WHERE tool = ? "
        "AND status IN ('pending', 'awaiting_second')", (TOOL,))
    for r in rows:
        try:
            if json.loads(r["args_json"] or "{}").get("item_id") == item_id:
                return r["id"]
        except (TypeError, ValueError):
            continue
    return None


def _close(db: Database, item_id: int, status: str) -> None:
    aid = _open_for(db, item_id)
    if aid is None:
        return
    now = now_iso()
    db.execute(
        "UPDATE approvals SET status = ?, decided_at = ?, executed_at = ?, "
        "result_ok = ? WHERE id = ? AND status IN ('pending', 'awaiting_second')",
        (status, now, now if status == "executed" else None,
         1 if status == "executed" else 0, aid))
    from .notifications import mark_job_read

    mark_job_read(db, f"approval:{aid}")


def approved(db: Database, item_id: int) -> None:
    """The item was approved elsewhere: close its approval."""
    _close(db, item_id, "executed")


def rejected(db: Database, item_id: int) -> None:
    """The item was deleted elsewhere: close its approval."""
    _close(db, item_id, "rejected")


def execute(db: Database, args: dict) -> dict:
    """What the approval engine runs for an approved memory_approve."""
    raw = args.get("item_id")
    if not isinstance(raw, int) or isinstance(raw, bool):
        return {"ok": False, "error": "bad memory item id"}
    item_id = raw
    result = memory.approve_memory(db, item_id)
    if result.get("ok"):
        item = result["item"]
        audit.log_event(db, actor="user", kind="memory", action="approve",
                        target=item["key"],
                        detail=f"content_chars={len(item['content'])}",
                        status="ok")
    return result


def reject_item(db: Database, item_id: int) -> dict:
    """The approval engine rejected it: delete the proposal + audit."""
    result = memory.delete_memory(db, item_id)
    if result.get("ok"):
        item = result["item"]
        audit.log_event(db, actor="user", kind="memory", action="reject",
                        target=item["key"],
                        detail=f"content_chars={len(item['content'])}",
                        status="ok")
    return result
