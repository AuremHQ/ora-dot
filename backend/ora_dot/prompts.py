"""Prompt library — saved prompts, Dot v2 chat table-stakes.

A saved prompt is a title + a body. The user saves a prompt they
reuse, picks it from the library in the composer, and the body goes
into the input box (the user still sends it — picking a prompt never
sends anything by itself). Prompts are local only, like everything
else in Dot.
"""

from . import audit
from .database import Database, row_to_dict

MAX_TITLE = 80
MAX_BODY = 4000


def list_prompts(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT id, title, body, created_at, updated_at FROM saved_prompts "
        "ORDER BY updated_at DESC")
    return [row_to_dict(r) for r in rows]


def create_prompt(db: Database, title: str, body: str) -> dict:
    title = (title or "").strip()
    body = (body or "").strip()
    if not title:
        return {"ok": False, "error": "prompt title is empty"}
    if not body:
        return {"ok": False, "error": "prompt text is empty"}
    if len(title) > MAX_TITLE:
        return {"ok": False,
                "error": f"prompt title is over {MAX_TITLE} characters"}
    if len(body) > MAX_BODY:
        return {"ok": False,
                "error": f"prompt text is over {MAX_BODY} characters"}
    now = audit.now_iso()
    cur = db.execute(
        "INSERT INTO saved_prompts (title, body, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)", (title, body, now, now))
    prompt = db.query_one(
        "SELECT id, title, body, created_at, updated_at FROM saved_prompts "
        "WHERE id = ?", (cur.lastrowid,))
    audit.log_event(db, actor="user", kind="prompt", action="create",
                    target=title, detail=f"body_chars={len(body)}",
                    status="ok")
    return {"ok": True, "prompt": row_to_dict(prompt)}


def update_prompt(db: Database, prompt_id: int, title: str | None,
                  body: str | None) -> dict:
    row = db.query_one(
        "SELECT id, title, body, created_at, updated_at FROM saved_prompts "
        "WHERE id = ?", (prompt_id,))
    if row is None:
        return {"ok": False, "error": f"prompt {prompt_id} not found"}
    new_title = (title.strip() if title is not None else row["title"])
    new_body = (body.strip() if body is not None else row["body"])
    if not new_title:
        return {"ok": False, "error": "prompt title is empty"}
    if not new_body:
        return {"ok": False, "error": "prompt text is empty"}
    if len(new_title) > MAX_TITLE:
        return {"ok": False,
                "error": f"prompt title is over {MAX_TITLE} characters"}
    if len(new_body) > MAX_BODY:
        return {"ok": False,
                "error": f"prompt text is over {MAX_BODY} characters"}
    db.execute(
        "UPDATE saved_prompts SET title = ?, body = ?, updated_at = ? "
        "WHERE id = ?", (new_title, new_body, audit.now_iso(), prompt_id))
    prompt = db.query_one(
        "SELECT id, title, body, created_at, updated_at FROM saved_prompts "
        "WHERE id = ?", (prompt_id,))
    audit.log_event(db, actor="user", kind="prompt", action="update",
                    target=new_title, detail="", status="ok")
    return {"ok": True, "prompt": row_to_dict(prompt)}


def delete_prompt(db: Database, prompt_id: int) -> dict:
    row = db.query_one(
        "SELECT id, title, body, created_at, updated_at FROM saved_prompts "
        "WHERE id = ?", (prompt_id,))
    if row is None:
        return {"ok": False, "error": f"prompt {prompt_id} not found"}
    db.execute("DELETE FROM saved_prompts WHERE id = ?", (prompt_id,))
    audit.log_event(db, actor="user", kind="prompt", action="delete",
                    target=row["title"], detail="", status="ok")
    return {"ok": True, "prompt": row_to_dict(row)}
