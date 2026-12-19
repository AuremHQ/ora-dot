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

import contextlib
import re
from pathlib import Path

from .audit import now_iso
from .config import Settings
from .database import Database, row_to_dict

_TITLE_MAX = 200
_SEARCH_LIMIT = 20

# Passages (P2): a document is split into citable passages, each with a
# stable ID "d<doc>-p<index>". The model is shown ONLY these IDs, and
# the backend verifies a cited ID against the IDs the tools returned
# in the same run. Splitting is deterministic: same text, same IDs.
_PASSAGE_MAX = 600
_PASSAGE_RE = re.compile(r"^d(\d+)-p(\d+)$")


def passage_id(doc_id: int, index: int) -> str:
    """Stable ID for one passage of one document."""
    return f"d{doc_id}-p{index}"


def parse_passage_id(passage_id_: str) -> tuple[int, int] | None:
    """Parse "d12-p3" -> (12, 3). None for anything else."""
    m = _PASSAGE_RE.match((passage_id_ or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _split_long(out: list[dict], pstart: int, para: str) -> None:
    """Append one paragraph to out, splitting it on sentence ends when
    it is longer than _PASSAGE_MAX. Spans are exact offsets in the
    paragraph, so a match offset always lands in one passage."""
    if len(para) <= _PASSAGE_MAX:
        out.append({"start": pstart, "end": pstart + len(para), "text": para})
        return
    cur_start: int | None = None
    cur_end = 0
    for m in re.finditer(r"[^.!?]+(?:[.!?]+|$)", para):
        s, e = m.span()
        if cur_start is not None and (cur_end - cur_start) + (e - s) > _PASSAGE_MAX:
            out.append({"start": pstart + cur_start, "end": pstart + cur_end,
                        "text": para[cur_start:cur_end].strip()})
            cur_start, cur_end = s, e
        else:
            if cur_start is None:
                cur_start = s
            cur_end = e
    if cur_start is not None:
        out.append({"start": pstart + cur_start, "end": pstart + cur_end,
                    "text": para[cur_start:cur_end].strip()})


def _passages_with_offsets(text: str) -> list[dict]:
    """Split text into passages with exact char offsets.

    Paragraphs (blank-line separated); a paragraph longer than
    _PASSAGE_MAX is split on sentence ends. Returns
    [{start, end, text}]."""
    out: list[dict] = []
    bounds = [m.span() for m in re.finditer(r"\n\s*\n", text)]
    spans: list[tuple[int, int]] = []
    prev = 0
    for s, e in bounds:
        spans.append((prev, s))
        prev = e
    spans.append((prev, len(text)))
    for s, e in spans:
        chunk = text[s:e]
        stripped = chunk.strip()
        if not stripped:
            continue
        pstart = s + (len(chunk) - len(chunk.lstrip()))
        _split_long(out, pstart, stripped)
    return out


def split_passages(text: str) -> list[str]:
    """The passage texts of a document, in order."""
    return [p["text"] for p in _passages_with_offsets(text or "")]


def get_passages(db: Database, doc_id: int) -> list[dict]:
    """Every passage of one document: {passage_id, doc_id, title, text}.

    Empty when the row is missing or the file cannot be read — an
    unreadable file has no citable passages.
    """
    doc = get_document(db, doc_id)
    if doc is None or not doc.get("ok"):
        return []
    return [{"passage_id": passage_id(doc_id, i), "doc_id": doc_id,
             "title": doc["title"], "text": p["text"]}
            for i, p in enumerate(_passages_with_offsets(doc.get("content") or ""))]


def resolve_passage(db: Database, passage_id_: str) -> dict | None:
    """Resolve one passage ID to its real excerpt from the store:
    {passage_id, doc_id, title, excerpt}. None when the ID is malformed,
    the document is gone, the index is out of range, or the file cannot
    be read. Re-reads the file, so it works after a restart."""
    parsed = parse_passage_id(passage_id_)
    if parsed is None:
        return None
    doc_id, index = parsed
    passages = get_passages(db, doc_id)
    if index >= len(passages):
        return None
    p = passages[index]
    return {"passage_id": p["passage_id"], "doc_id": doc_id,
            "title": p["title"], "excerpt": p["text"]}


def get_document_by_path(db: Database, path: str) -> dict | None:
    """The document row for an exact stored path, or None."""
    row = db.query_one("SELECT * FROM documents WHERE path = ?", (str(path),))
    return row_to_dict(row) if row is not None else None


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


def list_documents(db: Database, limit: int | None = None) -> list[dict]:
    """Documents, newest first (rows only — no file reads).

    limit caps the rows in SQL (the per-turn context list uses 10);
    None keeps the old all-rows behaviour for other callers.
    """
    sql = (
        "SELECT id, title, path, managed, created_at, updated_at"
        " FROM documents ORDER BY id DESC"
    )
    if limit is not None:
        rows = db.query(sql + " LIMIT ?", (int(limit),))
    else:
        rows = db.query(sql)
    return [row_to_dict(r) for r in rows]


def count_documents(db: Database) -> int:
    """Total document count (cheap COUNT(*), for "showing 10 of N")."""
    rows = db.query("SELECT COUNT(*) AS n FROM documents")
    return int(rows[0]["n"]) if rows else 0


def _like_escape(word: str) -> str:
    """Escape LIKE wildcards so a search word matches literally."""
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


MAX_QUERY_WORDS = 32  # distinct words used by search_documents


def search_documents(db: Database, query: str) -> list[dict]:
    """Search titles, paths, and file contents.

    Bag-of-words search: a document matches when ANY query word appears
    in its title/path or in its file content, ranked by how many distinct
    query words it matches (then newest first). Strict AND cannot work
    here: a comparison question names two documents, and no single
    document contains both names — "Bluepeak Northline training" must
    return both proposals. Returns up to 20 matches: {id, title, path,
    snippet, passage_id}. A match in the title or path returns the title
    as the snippet; a content match returns the text around the first
    word hit.
    P2: a content-only match also carries the passage_id of the passage
    the first word hit sits in, so the model can cite it — and only it.
    A title/path match carries passage_id None: the snippet is the
    title, not document text, so there is nothing to cite. The matching
    itself is unchanged; this only labels where a content match is.
    """
    # F-24: one OR clause per word; SQLite refuses a ~1000-deep expression,
    # so a very long query crashed the search. Distinct words, first N only.
    words = list(dict.fromkeys((query or "").split()))[:MAX_QUERY_WORDS]
    if not words:
        return []
    lowered_words = [w.lower() for w in words]
    clauses = []
    params: list[str] = []
    for w in words:
        clauses.append("(title LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\')")
        params.extend([f"%{_like_escape(w)}%", f"%{_like_escape(w)}%"])
    rows = db.query(
        "SELECT id, title, path FROM documents"
        f" WHERE {' OR '.join(clauses)} ORDER BY id DESC",
        tuple(params),
    )
    scored: dict[int, dict] = {}
    for r in rows:
        title = (r["title"] or "").lower()
        path = (r["path"] or "").lower()
        score = sum(1 for w in lowered_words if w in title or w in path)
        scored[r["id"]] = {
            "id": r["id"], "title": r["title"], "path": r["path"],
            "snippet": r["title"], "score": score,
            # Title/path match: no passage retrieved, nothing to cite.
            "passage_id": None,
        }
    if len(scored) < _SEARCH_LIMIT:
        all_rows = db.query("SELECT id, title, path FROM documents ORDER BY id DESC")
        for r in all_rows:
            # An unreadable file is skipped, never fatal.
            text = None
            with contextlib.suppress(OSError, UnicodeDecodeError,
                                    TypeError):
                text = Path(r["path"]).read_text(encoding="utf-8")
            if text is None:
                continue
            lowered = text.lower()
            hits = [w for w in lowered_words if w in lowered]
            if not hits:
                continue
            if r["id"] in scored:
                # Content evidence adds to the score; keep the title snippet.
                scored[r["id"]]["score"] += len(hits)
                continue
            first = min(hits, key=lambda w: lowered.find(w))
            idx = lowered.find(first)
            pid = None
            for i, p in enumerate(_passages_with_offsets(text)):
                if p["start"] <= idx < p["end"]:
                    pid = passage_id(r["id"], i)
                    break
            scored[r["id"]] = {
                "id": r["id"], "title": r["title"], "path": r["path"],
                "snippet": _snippet(text, first), "score": len(hits),
                "passage_id": pid,
            }
            if len(scored) >= _SEARCH_LIMIT:
                break
    ordered = sorted(scored.values(), key=lambda d: (-d["score"], -d["id"]))
    return [
        {"id": d["id"], "title": d["title"], "path": d["path"],
         "snippet": d["snippet"], "passage_id": d["passage_id"]}
        for d in ordered[:_SEARCH_LIMIT]
    ]


def delete_document(db: Database, settings: Settings, doc_id: int) -> dict:
    """Delete a document row. A managed file is deleted too; a
    registered file is left alone. Returns {"ok": True} or an error."""
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        return _err(f"document {doc_id} not found")
    doc = row_to_dict(row)
    db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    if doc["managed"]:
        # A stuck file must not fail the delete.
        with contextlib.suppress(OSError, TypeError):
            Path(doc["path"]).unlink(missing_ok=True)
    return {"ok": True, "document": doc}

