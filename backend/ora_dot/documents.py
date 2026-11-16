"""Document store (Phase 3).

Documents the app can summarize, extract from, draft, and compare.
Two kinds of rows:

- Managed (managed=1): the file lives in <data_dir>/documents/<id>.md,
  created by the app (the ``save_document`` tool, the API, a draft).
  Deleting the row deletes the file too.
- Registered (managed=0): an existing file anywhere on the machine,
  pointed at by path. Deleting the row never touches the file.

Content search reads the files (managed and registered alike) — a file
that cannot be read is skipped, never an error.

This module does the storage only. Callers write the audit event:
the API routes log kind="document" (actor "user"), the tool path is
covered by the tool call's own audit row in tools.run_tool.
"""

from pathlib import Path

from .audit import now_iso
from .config import Settings
from .database import Database, row_to_dict

_TITLE_MAX = 200
_SEARCH_LIMIT = 20


def docs_dir(settings: Settings) -> Path:
    """Where managed document files live."""
    path = settings.data_dir / "documents"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def _clean_title(title: str) -> str:
    title = (title or "").strip()
    return title[:_TITLE_MAX] if len(title) > _TITLE_MAX else title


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


def create_document(db: Database, settings: Settings, title: str, content: str) -> dict:
    """Create a managed document. Returns {"ok", "document"} or an error."""
    title = _clean_title(title)
    if not title:
        return _err("title must not be empty")
    content = content if isinstance(content, str) else ""
    now = now_iso()
    cur = db.execute(
        "INSERT INTO documents (title, path, managed, created_at, updated_at)"
        " VALUES (?, '', 1, ?, ?)",
        (title, now, now),
    )
    doc_id = cur.lastrowid
    path = docs_dir(settings) / f"{doc_id}.md"
    try:
        path.write_text(content, encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — disk error: roll the row back
        db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return _err(f"cannot write document file: {e}")
    db.execute(
        "UPDATE documents SET path = ? WHERE id = ?", (str(path), doc_id)
    )
    return {"ok": True, "document": get_document(db, doc_id)}


def update_document(
    db: Database, settings: Settings, doc_id: int,
    title: str | None = None, content: str | None = None,
) -> dict:
    """Update a managed document's title and/or content.

    Registered documents cannot be updated through the store — the file
    belongs to the user, not to the app.
    """
    row = get_document(db, doc_id)
    if row is None:
        return _err(f"document {doc_id} not found")
    if not row["managed"]:
        return _err(f"document {doc_id} is registered, not managed — "
                    "edit the file itself instead")
    new_title = _clean_title(title) if title is not None else row["title"]
    if not new_title:
        return _err("title must not be empty")
    if content is not None:
        try:
            Path(row["path"]).write_text(content, encoding="utf-8")
        except Exception as e:  # noqa: BLE001 — disk error is data
            return _err(f"cannot write document file: {e}")
    db.execute(
        "UPDATE documents SET title = ?, updated_at = ? WHERE id = ?",
        (new_title, now_iso(), doc_id),
    )
    return {"ok": True, "document": get_document(db, doc_id)}


def register_document(db: Database, settings: Settings, title: str, path: str) -> dict:
    """Register an existing file in the store. The file is not copied
    and never deleted by the app. Returns {"ok", "document"} or an error."""
    title = _clean_title(title)
    if not title:
        return _err("title must not be empty")
    p = Path(path or "").expanduser()
    if not p.is_absolute():
        p = settings.workdir / p
    if not p.is_file():
        return _err(f"no such file: {p}")
    now = now_iso()
    cur = db.execute(
        "INSERT INTO documents (title, path, managed, created_at, updated_at)"
        " VALUES (?, ?, 0, ?, ?)",
        (title, str(p), now, now),
    )
    return {"ok": True, "document": get_document(db, cur.lastrowid)}


def get_document(db: Database, doc_id: int) -> dict | None:
    """One document row, with its content read from disk.

    Returns None when the row does not exist; when the file is missing
    the row still returns, with content "" and ok=False.
    """
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        return None
    doc = row_to_dict(row)
    try:
        doc["content"] = Path(doc["path"]).read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 — missing/unreadable file is data
        doc["content"] = ""
        doc["ok"] = False
    else:
        doc["ok"] = True
    return doc


def list_documents(db: Database) -> list[dict]:
    """All documents, newest first (rows only — no file reads)."""
    rows = db.query(
        "SELECT id, title, path, managed, created_at, updated_at"
        " FROM documents ORDER BY id DESC"
    )
    return [row_to_dict(r) for r in rows]


def search_documents(db: Database, query: str) -> list[dict]:
    """Search titles, paths, and file contents.

    Returns up to 20 matches: {id, title, path, snippet}. A match in
    the title or path returns the title as the snippet; a content match
    returns the text around the first hit.
    """
    query = (query or "").strip()
    if not query:
        return []
    like = f"%{query}%"
    rows = db.query(
        "SELECT id, title, path, managed FROM documents"
        " WHERE title LIKE ? OR path LIKE ? ORDER BY id DESC",
        (like, like),
    )
    seen: dict[int, dict] = {}
    for r in rows:
        d = row_to_dict(r)
        seen[d["id"]] = {
            "id": d["id"], "title": d["title"], "path": d["path"],
            "snippet": d["title"],
        }
    if len(seen) < _SEARCH_LIMIT:
        all_rows = db.query("SELECT id, title, path FROM documents ORDER BY id DESC")
        for r in all_rows:
            if r["id"] in seen:
                continue
            try:
                text = Path(r["path"]).read_text(encoding="utf-8")
            except Exception:  # noqa: BLE001 — unreadable file: skip it
                continue
            if query.lower() in text.lower():
                seen[r["id"]] = {
                    "id": r["id"], "title": r["title"], "path": r["path"],
                    "snippet": _snippet(text, query),
                }
            if len(seen) >= _SEARCH_LIMIT:
                break
    return list(seen.values())[:_SEARCH_LIMIT]


def delete_document(db: Database, settings: Settings, doc_id: int) -> dict:
    """Delete a document row. A managed file is deleted too; a
    registered file is left alone. Returns {"ok": True} or an error."""
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        return _err(f"document {doc_id} not found")
    doc = row_to_dict(row)
    db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    if doc["managed"]:
        try:
            Path(doc["path"]).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 — a stuck file must not fail the delete
            pass
    return {"ok": True, "document": doc}
