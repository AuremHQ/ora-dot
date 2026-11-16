"""User-approved local memory (Phase 3).

Preferences and knowledge the user explicitly approves, stored locally
in SQLite, never sent anywhere. Nothing becomes active memory without
the user's say-so:

- The user adds an item directly (API / Memory view) -> 'approved'.
- The model proposes one (the ``remember`` tool) -> 'proposed'. It is
  NOT shown to the model and NOT used until the user approves it.
- The user can see every item and delete any of them (API / Memory view).

This module does the storage only. Callers write the audit event:
the API routes log kind="memory" (actor "user"), the tool path is
covered by the tool call's own audit row in tools.run_tool.
"""

from .audit import now_iso
from .database import Database, row_to_dict

KINDS = {"preference", "fact", "instruction", "project"}
STATUSES = {"proposed", "approved"}

_KEY_MAX = 120
_CONTENT_MAX = 4000
_CONTEXT_CONTENT_MAX = 300


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def propose_memory(
    db: Database,
    key: str,
    kind: str,
    content: str,
    approved: bool = False,
) -> dict:
    """Create a memory item. Returns {"ok", "item"} or {"ok": False, "error"}.

    ``approved=True`` is only for the user adding memory directly — the
    user IS the approver. The model always proposes (approved=False).
    """
    key = (key or "").strip()
    kind = (kind or "").strip()
    content = (content or "").strip()
    if not key:
        return _err("key must not be empty")
    if len(key) > _KEY_MAX:
        return _err(f"key must be at most {_KEY_MAX} characters")
    if kind not in KINDS:
        return _err(f"kind must be one of {sorted(KINDS)}, got '{kind}'")
    if not content:
        return _err("content must not be empty")
    if len(content) > _CONTENT_MAX:
        return _err(f"content must be at most {_CONTENT_MAX} characters")
    existing = db.query_one("SELECT id FROM memory_items WHERE key = ?", (key,))
    if existing is not None:
        return _err(f"a memory item with key '{key}' already exists")
    status = "approved" if approved else "proposed"
    now = now_iso()
    cur = db.execute(
        "INSERT INTO memory_items (key, kind, content, status, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (key, kind, content, status, now, now),
    )
    return {"ok": True, "item": get_memory(db, cur.lastrowid)}


def approve_memory(db: Database, item_id: int) -> dict:
    """Approve a proposed item. Returns {"ok", "item"} or an error dict."""
    item = get_memory(db, item_id)
    if item is None:
        return _err(f"memory item {item_id} not found")
    if item["status"] == "approved":
        return _err(f"memory item {item_id} is already approved")
    db.execute(
        "UPDATE memory_items SET status = 'approved', updated_at = ? WHERE id = ?",
        (now_iso(), item_id),
    )
    return {"ok": True, "item": get_memory(db, item_id)}


def delete_memory(db: Database, item_id: int) -> dict:
    """Hard-delete a memory item. Returns {"ok": True} or an error dict."""
    item = get_memory(db, item_id)
    if item is None:
        return _err(f"memory item {item_id} not found")
    db.execute("DELETE FROM memory_items WHERE id = ?", (item_id,))
    return {"ok": True, "item": item}


def get_memory(db: Database, item_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM memory_items WHERE id = ?", (item_id,))
    return row_to_dict(row) if row is not None else None


def list_memory(db: Database, status: str | None = None) -> list[dict]:
    """All memory items, newest first. ``status`` filters to one status."""
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {sorted(STATUSES)}")
    if status is None:
        rows = db.query("SELECT * FROM memory_items ORDER BY id DESC")
    else:
        rows = db.query(
            "SELECT * FROM memory_items WHERE status = ? ORDER BY id DESC",
            (status,),
        )
    return [row_to_dict(r) for r in rows]


def approved_context(db: Database, limit: int = 50) -> str:
    """Approved memory as a short text block for the agent's system prompt.

    Only approved items appear — proposed items are never shown to the
    model. Returns "" when there is no approved memory.
    """
    rows = db.query(
        "SELECT key, kind, content FROM memory_items"
        " WHERE status = 'approved' ORDER BY id LIMIT ?",
        (max(1, limit),),
    )
    if not rows:
        return ""
    lines = []
    for r in rows:
        content = r["content"]
        if len(content) > _CONTEXT_CONTENT_MAX:
            content = content[:_CONTEXT_CONTENT_MAX] + "..."
        lines.append(f"- {r['key']} ({r['kind']}): {content}")
    return "\n".join(lines)
