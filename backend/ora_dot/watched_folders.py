"""Watched folders — folder -> knowledge base (lane K, 6.3).

A watched folder becomes a knowledge base: every .txt / .md file in
it is registered as a document (the same types the Documents pane
stores today), so Dot can search and cite them. A scan only READS:
it never writes, moves, or deletes a file in the folder, and it never
removes a document row when a file disappears — a missing file just
stops being citable (its row stays, exactly like a registered
document whose file was deleted by hand).

There is no background filesystem watcher in this build: a scan runs
when the user asks for it (Scan now in the Documents pane, or the
API). Continuous watching (Windows ReadDirectoryChangesW / inotify)
is the PC follow-up — the scan function is the same either way, so a
watcher only has to call ``scan_all`` on a timer.
"""

from pathlib import Path

from . import audit, documents
from .audit import now_iso
from .database import Database, row_to_dict

_WATCH_EXTS = {".txt", ".md"}


def _public(row) -> dict:
    d = row_to_dict(row)
    d["enabled"] = bool(d["enabled"])
    return d


def list_watched(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT * FROM watched_folders ORDER BY id ASC")
    return [_public(r) for r in rows]


def get_watched(db: Database, folder_id: int) -> dict | None:
    row = db.query_one(
        "SELECT * FROM watched_folders WHERE id = ?", (folder_id,))
    return _public(row) if row is not None else None


def add_watched(db: Database, folder: str) -> dict:
    """Watch a folder. The folder must exist and be a directory.
    Watching the same folder twice is a no-op returning the row."""
    p = Path(str(folder or "")).expanduser()
    if not p.is_absolute():
        return {"ok": False, "error": f"folder must be an absolute path: {folder}"}
    if not p.is_dir():
        return {"ok": False, "error": f"no such folder: {p}"}
    existing = db.query_one(
        "SELECT * FROM watched_folders WHERE folder = ?", (str(p),))
    if existing is not None:
        return {"ok": True, "folder": _public(existing),
                "note": "already watched"}
    now = now_iso()
    cur = db.execute(
        "INSERT INTO watched_folders (folder, enabled, created_at, "
        "updated_at) VALUES (?, 1, ?, ?)",
        (str(p), now, now),
    )
    audit.log_event(db, actor="user", kind="watched-folder",
                    action="add", target=str(p), detail="",
                    status="ok")
    return {"ok": True, "folder": get_watched(db, cur.lastrowid)}


def set_enabled(db: Database, folder_id: int, enabled: bool) -> dict:
    row = get_watched(db, folder_id)
    if row is None:
        return {"ok": False, "error": f"watched folder {folder_id} not found"}
    db.execute(
        "UPDATE watched_folders SET enabled = ?, updated_at = ? "
        "WHERE id = ?",
        (1 if enabled else 0, now_iso(), folder_id),
    )
    return {"ok": True, "folder": get_watched(db, folder_id)}


def remove_watched(db: Database, folder_id: int) -> dict:
    """Stop watching a folder. Documents registered from it stay in
    the store — unwatching never deletes knowledge."""
    row = get_watched(db, folder_id)
    if row is None:
        return {"ok": False, "error": f"watched folder {folder_id} not found"}
    db.execute("DELETE FROM watched_folders WHERE id = ?", (folder_id,))
    audit.log_event(db, actor="user", kind="watched-folder",
                    action="remove", target=row["folder"], detail="",
                    status="ok")
    return {"ok": True, "folder": row}


def _iter_files(folder: Path):
    """Every .txt/.md file under folder, newest first. Hidden
    directories (starting with '.') are skipped."""
    found = []
    for p in folder.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() not in _WATCH_EXTS:
            continue
        if any(part.startswith(".") for part in p.relative_to(folder).parts[:-1]):
            continue
        found.append(p)
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found


def scan_folder(db: Database, settings, folder: str) -> dict:
    """Register every new .txt/.md file in one folder as a document.

    Returns {"ok", "added", "already", "skipped", "errors"}: added is
    the list of new document titles, already the count already
    registered, skipped the non-text files ignored, errors any file
    that could not be registered (with its reason — never silent).
    """
    p = Path(str(folder or "")).expanduser()
    if not p.is_dir():
        return {"ok": False, "error": f"no such folder: {p}"}
    added: list[str] = []
    already = 0
    skipped = 0
    errors: list[dict] = []
    for f in _iter_files(p):
        if documents.get_document_by_path(db, str(f)) is not None:
            already += 1
            continue
        title = f.stem or f.name
        r = documents.register_document(db, settings, title, str(f))
        if r.get("ok"):
            added.append(title)
        else:
            errors.append({"path": str(f), "error": r.get("error", "")})
    # Count non-text files only at the top level for the report — the
    # walk above already skips them silently.
    for f in p.rglob("*"):
        if f.is_file() and f.suffix.lower() not in _WATCH_EXTS:
            skipped += 1
    audit.log_event(db, actor="user", kind="watched-folder",
                    action="scan", target=str(p),
                    detail=f"added={len(added)} already={already} "
                           f"errors={len(errors)}",
                    status="ok" if not errors else "failed")
    return {"ok": True, "folder": str(p), "added": added,
            "already": already, "skipped": skipped, "errors": errors}


def scan_all(db: Database, settings) -> dict:
    """Scan every enabled watched folder. One folder failing never
    stops the others."""
    results = []
    for row in list_watched(db):
        if not row["enabled"]:
            continue
        r = scan_folder(db, settings, row["folder"])
        r["folder_id"] = row["id"]
        results.append(r)
    return {"ok": True, "folders": results,
            "added": sum(len(r.get("added", [])) for r in results)}
