"""Projects (folders) for conversations — Dot v2 chat table-stakes.

A project is just a name. A conversation belongs to at most one
project (conversations.project_id, NULL = no project). Deleting a
project never deletes a chat: its conversations are unassigned
first (project_id -> NULL) and stay exactly where they were.

Listing conversations is here too: newest activity first, with the
message count, optionally filtered to one project and by history
state (active / pinned / archived / trash / all — Lane C rebase
dedup). Temporary (incognito) chats are never stored, so they
never appear here.
"""

from . import audit
from .database import Database, row_to_dict

MAX_PROJECT_NAME = 60


def list_projects(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT id, name, created_at FROM projects ORDER BY name")
    return [row_to_dict(r) for r in rows]


def create_project(db: Database, name: str) -> dict:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "project name is empty"}
    if len(name) > MAX_PROJECT_NAME:
        return {"ok": False,
                "error": f"project name is over {MAX_PROJECT_NAME} characters"}
    existing = db.query_one(
        "SELECT id FROM projects WHERE name = ?", (name,))
    if existing is not None:
        return {"ok": False, "error": f"a project named '{name}' already exists"}
    cur = db.execute(
        "INSERT INTO projects (name, created_at) VALUES (?, ?)",
        (name, audit.now_iso()))
    project = db.query_one(
        "SELECT id, name, created_at FROM projects WHERE id = ?",
        (cur.lastrowid,))
    audit.log_event(db, actor="user", kind="project", action="create",
                    target=name, detail="", status="ok")
    return {"ok": True, "project": row_to_dict(project)}


def rename_project(db: Database, project_id: int, name: str) -> dict:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "project name is empty"}
    if len(name) > MAX_PROJECT_NAME:
        return {"ok": False,
                "error": f"project name is over {MAX_PROJECT_NAME} characters"}
    row = db.query_one(
        "SELECT id, name, created_at FROM projects WHERE id = ?",
        (project_id,))
    if row is None:
        return {"ok": False, "error": f"project {project_id} not found"}
    clash = db.query_one(
        "SELECT id FROM projects WHERE name = ? AND id != ?",
        (name, project_id))
    if clash is not None:
        return {"ok": False, "error": f"a project named '{name}' already exists"}
    db.execute("UPDATE projects SET name = ? WHERE id = ?", (name, project_id))
    project = db.query_one(
        "SELECT id, name, created_at FROM projects WHERE id = ?",
        (project_id,))
    audit.log_event(db, actor="user", kind="project", action="rename",
                    target=name, detail=f"project {project_id}", status="ok")
    return {"ok": True, "project": row_to_dict(project)}


def delete_project(db: Database, project_id: int) -> dict:
    row = db.query_one(
        "SELECT id, name, created_at FROM projects WHERE id = ?",
        (project_id,))
    if row is None:
        return {"ok": False, "error": f"project {project_id} not found"}
    # Chats are never deleted with their project — they are
    # unassigned and stay in the list.
    db.execute(
        "UPDATE conversations SET project_id = NULL WHERE project_id = ?",
        (project_id,))
    db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    audit.log_event(db, actor="user", kind="project", action="delete",
                    target=row["name"],
                    detail="conversations unassigned, none deleted",
                    status="ok")
    return {"ok": True, "project": row_to_dict(row)}


def list_conversations(db: Database, project_id: int | None = None,
                       state: str = "active",
                       bot_id: str | None = None) -> list[dict]:
    """List conversations, newest activity first, with the message
    count, optionally filtered to one project — and, since the Lane C
    rebase dedup, by history state (the single GET /api/conversations
    endpoint serves both callers; Lane C's own list endpoint was
    dropped, never a second route). state: active (default — not
    archived, not trashed) | pinned | archived | trash | all. Rows
    also carry Lane C's pinned / archived / trashed / parent_id
    flags (booleans) plus lane A's summary, so the history panel
    and the Projects bar read the same rows. Pinned chats come
    first, then newest first. An unknown state raises ValueError
    (the endpoint turns it into a 400, never a silent empty list).
    bot_id (Phase 1) filters to one bot's threads — the roster
    switch opens the first row, the bot's own thread."""
    where = {
        "all": "1 = 1",
        "active": "c.trashed = 0 AND c.archived = 0",
        "pinned": "c.trashed = 0 AND c.pinned = 1",
        "archived": "c.trashed = 0 AND c.archived = 1",
        "trash": "c.trashed = 1",
    }.get(state)
    if where is None:
        raise ValueError(f"unknown conversation state: {state}")
    select = (
        "SELECT c.id, c.title, c.summary, c.project_id, c.bot_id, "
        "c.temporary, "
        "c.pinned, c.archived, c.trashed, c.parent_id, "
        "c.created_at, c.updated_at, COUNT(m.id) AS message_count "
        "FROM conversations c LEFT JOIN messages m "
        "ON m.conversation_id = c.id ")
    clauses = [where]
    params: list = []
    if project_id is not None:
        clauses.append("c.project_id = ?")
        params.append(project_id)
    if bot_id is not None:
        clauses.append("c.bot_id = ?")
        params.append(bot_id)
    rows = db.query(select + "WHERE " + " AND ".join(clauses) +
                    " GROUP BY c.id ORDER BY c.pinned DESC, "
                    "c.updated_at DESC",
                    tuple(params))
    out = []
    for r in rows:
        d = row_to_dict(r)
        for key in ("pinned", "archived", "trashed"):
            d[key] = bool(d[key])
        out.append(d)
    return out


def set_conversation_project(db: Database, conversation_id: str,
                             project_id: int | None) -> dict:
    row = db.query_one(
        "SELECT id, title, project_id, temporary, created_at, updated_at "
        "FROM conversations WHERE id = ?", (conversation_id,))
    if row is None:
        return {"ok": False,
                "error": f"conversation {conversation_id} not found"}
    if project_id is not None:
        project = db.query_one(
            "SELECT id FROM projects WHERE id = ?", (project_id,))
        if project is None:
            return {"ok": False, "error": f"project {project_id} not found"}
    db.execute(
        "UPDATE conversations SET project_id = ? WHERE id = ?",
        (project_id, conversation_id))
    updated = db.query_one(
        "SELECT id, title, project_id, temporary, created_at, updated_at "
        "FROM conversations WHERE id = ?", (conversation_id,))
    audit.log_event(db, actor="user", kind="conversation",
                    action="move_to_project", target=conversation_id,
                    detail=f"project_id={project_id}", status="ok")
    return {"ok": True, "conversation": row_to_dict(updated)}
