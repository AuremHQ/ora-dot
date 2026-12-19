"""Notes (Phase 3).

Notes and project knowledge the skills can read and write. A note is a
short record — title, body, comma-separated tags — kept in SQLite.
The agent reads them with ``search_notes`` and writes them with
``save_note``; the user reads, edits, and deletes them in the Notes
view (API below).

This module does the storage only. Callers write the audit event:
the API routes log kind="note" (actor "user"), the tool path is
covered by the tool call's own audit row in tools.run_tool.
"""

from .audit import now_iso
from .database import Database, row_to_dict

_TITLE_MAX = 200
_BODY_MAX = 20000
_SEARCH_LIMIT = 20


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def _clean_title(title: str) -> str:
    title = (title or "").strip()
    return title[:_TITLE_MAX] if len(title) > _TITLE_MAX else title


def _clean_tags(tags: str) -> str:
    if not isinstance(tags, str):
        return ""
    parts = [p.strip() for p in tags.split(",") if p.strip()]
    return ", ".join(parts)


def _snippet(text: str, query: str, width: int = 120) -> str:
    """A short piece of text around the first match of query."""
    idx = text.lower().find(query.lower())
    if idx < 0:
        return text[:width] + ("..." if len(text) > width else "")
    start = max(0, idx - 40)
    end = min(len(text), idx + len(query) + 80)
    piece = text[start:end]
    if start > 0:
        piece = "..." + piece
    if end < len(text):
        piece = piece + "..."
    return piece


def create_note(db: Database, title: str, body: str = "", tags: str = "") -> dict:
    """Create a note. Returns {"ok", "note"} or an error dict."""
    title = _clean_title(title)
    if not title:
        return _err("title must not be empty")
    body = body if isinstance(body, str) else ""
    if len(body) > _BODY_MAX:
        return _err(f"body must be at most {_BODY_MAX} characters")
    now = now_iso()
    cur = db.execute(
        "INSERT INTO notes (title, body, tags, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (title, body, _clean_tags(tags), now, now),
    )
    return {"ok": True, "note": get_note(db, cur.lastrowid)}


def update_note(
    db: Database, note_id: int,
    title: str | None = None, body: str | None = None, tags: str | None = None,
) -> dict:
    """Update a note's title and/or body and/or tags."""
    note = get_note(db, note_id)
    if note is None:
        return _err(f"note {note_id} not found")
    new_title = _clean_title(title) if title is not None else note["title"]
    if not new_title:
        return _err("title must not be empty")
    new_body = note["body"] if body is None else (body if isinstance(body, str) else "")
    if len(new_body) > _BODY_MAX:
        return _err(f"body must be at most {_BODY_MAX} characters")
    new_tags = note["tags"] if tags is None else _clean_tags(tags)
    db.execute(
        "UPDATE notes SET title = ?, body = ?, tags = ?, updated_at = ? WHERE id = ?",
        (new_title, new_body, new_tags, now_iso(), note_id),
    )
    return {"ok": True, "note": get_note(db, note_id)}


def delete_note(db: Database, note_id: int) -> dict:
    """Hard-delete a note. Returns {"ok": True} or an error dict."""
    note = get_note(db, note_id)
    if note is None:
        return _err(f"note {note_id} not found")
    db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    return {"ok": True, "note": note}


def get_note(db: Database, note_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM notes WHERE id = ?", (note_id,))
    return row_to_dict(row) if row is not None else None


def list_notes(db: Database, limit: int | None = None) -> list[dict]:
    """Notes, newest first.

    limit caps the rows in SQL (the per-turn context list uses 10);
    None keeps the old all-rows behaviour for other callers.
    """
    if limit is not None:
        rows = db.query(
            "SELECT * FROM notes ORDER BY id DESC LIMIT ?", (int(limit),)
        )
    else:
        rows = db.query("SELECT * FROM notes ORDER BY id DESC")
    return [row_to_dict(r) for r in rows]


def count_notes(db: Database) -> int:
    """Total note count (cheap COUNT(*), for "showing 10 of N")."""
    rows = db.query("SELECT COUNT(*) AS n FROM notes")
    return int(rows[0]["n"]) if rows else 0


def search_notes(db: Database, query: str) -> list[dict]:
    """Search titles, bodies, and tags. Returns up to 20 matches:
    {id, title, tags, snippet}."""
    query = (query or "").strip()
    if not query:
        return []
    like = f"%{query}%"
    rows = db.query(
        "SELECT * FROM notes"
        " WHERE title LIKE ? OR body LIKE ? OR tags LIKE ?"
        " ORDER BY id DESC LIMIT ?",
        (like, like, like, _SEARCH_LIMIT),
    )
    out = []
    for r in rows:
        note = row_to_dict(r)
        if query.lower() in note["title"].lower():
            snippet = note["title"]
        elif query.lower() in note["tags"].lower():
            snippet = f"tags: {note['tags']}"
        else:
            snippet = _snippet(note["body"], query)
        out.append({
            "id": note["id"], "title": note["title"],
            "tags": note["tags"], "snippet": snippet,
        })
    return out
