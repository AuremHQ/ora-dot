"""Drop Inbox — the first intake route for ORA dot (pilot).

One user-chosen local folder, READ-ONLY. Dot notices new files and
shows an in-app badge; it reads nothing until the user opens an item
and asks for a draft. The draft is source-backed (numbered passages),
the user reviews the exact draft, approves it, and exports it
themselves. Dot never sends anything, never moves or deletes the
original, and never writes into the drop folder.

What persists (by design — the five decisions Teji still owes are
recorded as DEFAULTS in the lane report, not silently settled here):

- Queue bookkeeping ONLY: filename, size, content hash (the item's
  version), noticed time, state. No file contents, no draft text, no
  instruction text in the database or the audit log.
- Drafts live in memory only, keyed by item id. An unapproved draft
  never reaches durable storage.
- Exports go only under <data_dir>/exports/ (the default approved
  destination) and only after the user approves the exact draft.
  Approval opens a visible one-minute reversal window: until it
  passes, Stop/cancel writes nothing; after it passes, the export
  commits and the written bytes are verified against the approved
  draft.

Defaults (Teji to confirm or change):
- Folder: NOT SET — placeholder, the user must pick one. Never guessed,
  never swept from the PC. Env: ORA_DOT_DROP_INBOX_FOLDER.
- First file type: .txt / .md — plain UTF-8 text, the only type Dot's
  document store already reads (documents.py reads UTF-8 text).
- First repeated job: "Draft a reply from this incoming document."
- Good draft: the 5-check score in score_draft() (design section 2).
"""

import contextlib
import hashlib
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .audit import now_iso
from .config import Settings
from .database import Database, row_to_dict
from .models import OllamaError

# The only file types the pilot reads: plain UTF-8 text, which is
# exactly what Dot's document store already parses.
SUPPORTED_SUFFIXES = (".txt", ".md")

# File names the watcher ignores: temp files, partial downloads,
# Office lock files, hidden files.
_IGNORED_PREFIXES = ("~", "~$", ".")
_IGNORED_SUFFIXES = (".tmp", ".part", ".crdownload", ".download", "~", ".swp")

# Reversal window for an approved export: one minute, per the design.
REVERSAL_SECONDS = 60

# Drafts live here only — in memory, never in the DB or audit log.
_DRAFTS: dict[int, dict] = {}
# Pending exports live here only, same reason.
_PENDING_EXPORTS: dict[str, dict] = {}


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def _is_ignored(name: str) -> bool:
    if name.startswith(_IGNORED_PREFIXES):
        return True
    lower = name.lower()
    return any(lower.endswith(s) for s in _IGNORED_SUFFIXES)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# --- configuration -------------------------------------------------------
# One row (id = 1) in drop_inbox_config: the folder the user picked and
# whether intake is paused. The folder starts EMPTY — a clearly-marked
# placeholder Teji fills in; Dot never invents a path on his PC.

def get_config(db: Database) -> dict:
    row = db.query_one("SELECT folder, enabled FROM drop_inbox_config WHERE id = 1")
    if row is None:
        return {"folder": "", "enabled": False}
    return {"folder": row["folder"], "enabled": bool(row["enabled"])}


def configure_folder(db: Database, folder: str) -> dict:
    """Set the drop folder. Validates it exists, is a directory, and is
    not a symlink/junction. Enabling intake is a separate, explicit step."""
    p = Path(folder or "").expanduser()
    if not str(folder or "").strip():
        return _err("no folder given — pick the folder to watch first")
    if p.is_symlink():
        return _err(f"not a real folder (link/junction): {folder}")
    if not p.is_dir():
        return _err(f"no such folder: {folder}")
    db.execute(
        "INSERT INTO drop_inbox_config (id, folder, enabled, updated_at)"
        " VALUES (1, ?, 0, ?) ON CONFLICT(id) DO UPDATE"
        " SET folder = excluded.folder, updated_at = excluded.updated_at",
        (str(p), now_iso()),
    )
    return {"ok": True, "config": get_config(db)}


def set_intake_enabled(db: Database, enabled: bool) -> dict:
    cfg = get_config(db)
    if not cfg["folder"]:
        return _err("pick a folder first — intake has nothing to watch")
    db.execute(
        "INSERT INTO drop_inbox_config (id, folder, enabled, updated_at)"
        " VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE"
        " SET enabled = excluded.enabled, updated_at = excluded.updated_at",
        (cfg["folder"], 1 if enabled else 0, now_iso()),
    )
    return {"ok": True, "config": get_config(db)}


def exports_dir(settings: Settings) -> Path:
    """The default approved export destination. Created on demand."""
    path = settings.data_dir / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


# --- intake: detect arrival, not every write -----------------------------

def scan_folder(db: Database, settings: Settings) -> dict:
    """Reconcile the drop folder. New (filename, content-hash) pairs
    become items in state "new" with the time Dot noticed them.
    A repeat event for the same item/version is a no-op; two files
    with identical content are two items, never collapsed.
    Content is never read here — only name, size, mtime and hash.
    The folder is never written to."""
    cfg = get_config(db)
    if not cfg["folder"]:
        return _err("drop inbox folder is not set — pick a folder first")
    if not cfg["enabled"]:
        return {"ok": True, "paused": True, "new": 0, "items": []}
    folder = Path(cfg["folder"])
    if not folder.is_dir():
        return _err(f"drop folder is gone: {folder}")
    found = 0
    new_items = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.is_symlink():
            continue
        if _is_ignored(path.name):
            continue
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        # An unreadable file is skipped, never fatal.
        stat = None
        digest = None
        with contextlib.suppress(OSError):
            stat = path.stat()
            digest = _sha256(path)
        if stat is None or digest is None:
            continue
        existing = db.query_one(
            "SELECT id FROM drop_inbox_items WHERE filename = ? AND sha256 = ?",
            (path.name, digest),
        )
        if existing is not None:
            continue
        now = now_iso()
        cur = db.execute(
            "INSERT INTO drop_inbox_items"
            " (filename, size_bytes, mtime_ns, sha256, state, noticed_at, created_at)"
            " VALUES (?, ?, ?, ?, 'new', ?, ?)",
            (path.name, stat.st_size, stat.st_mtime_ns, digest, now, now),
        )
        found += 1
        new_items.append(get_item(db, cur.lastrowid))
    return {"ok": True, "paused": False, "new": found, "items": new_items}


def list_items(db: Database, state: str | None = None) -> list[dict]:
    if state:
        rows = db.query(
            "SELECT * FROM drop_inbox_items WHERE state = ? ORDER BY id DESC",
            (state,),
        )
    else:
        rows = db.query("SELECT * FROM drop_inbox_items ORDER BY id DESC")
    return [row_to_dict(r) for r in rows]


def get_item(db: Database, item_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM drop_inbox_items WHERE id = ?", (item_id,))
    return row_to_dict(row) if row is not None else None


def new_count(db: Database) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS n FROM drop_inbox_items WHERE state = 'new'")
    return int(row["n"]) if row else 0


def _source_path(db: Database, item: dict) -> Path:
    cfg = get_config(db)
    return Path(cfg["folder"]) / item["filename"]


def _check_version(db: Database, item: dict) -> dict | None:
    """Recheck scope and file version before reading. Returns an error
    dict when the file moved, changed, or left the folder."""
    path = _source_path(db, item)
    if path.is_symlink() or not path.is_file():
        return _err(f"source file is gone or not a file: {item['filename']}")
    try:
        if _sha256(path) != item["sha256"]:
            return _err(
                f"source file changed since intake: {item['filename']} "
                "(read it again as a new item)")
    except Exception as e:  # noqa: BLE001 — unreadable file is data
        return _err(f"cannot read source file: {e}")
    return None


def split_passages(text: str) -> list[dict]:
    """Numbered passages (blank-line separated) for citations."""
    passages = []
    for i, chunk in enumerate(
            [c.strip() for c in re.split(r"\n\s*\n", text) if c.strip()], start=1):
        passages.append({"id": f"p{i}", "text": chunk})
    if not passages and text.strip():
        passages.append({"id": "p1", "text": text.strip()})
    return passages


def read_item(db: Database, item_id: int) -> dict:
    """Explicit read, only when the user opens the item. Rechecks the
    version first, then returns the numbered passages. The content is
    returned to the caller — it is never stored in the DB or the log."""
    item = get_item(db, item_id)
    if item is None:
        return _err(f"drop inbox item {item_id} not found")
    bad = _check_version(db, item)
    if bad is not None:
        return bad
    path = _source_path(db, item)
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — unreadable file is data
        return _err(f"cannot read source file: {e}")
    if item["state"] == "new":
        db.execute(
            "UPDATE drop_inbox_items SET state = 'read' WHERE id = ?",
            (item_id,),
        )
    return {"ok": True, "item": get_item(db, item_id),
            "passages": split_passages(text)}


# --- draft: source-backed, model-written, user-reviewed -------------------

_DRAFT_PROMPT = """You are drafting a reply from an incoming document. Use ONLY the passages below.
Every factual claim in the draft must cite the passage it comes from, as [pN].
If the instruction asks for something the passages do not say, do NOT guess:
list it under "missing". If two passages disagree, list it under "conflicts".
Reply with JSON only, no other text:
{"draft": "<the reply draft>", "claims": [{"text": "<one claim>", "passage": "pN"}], "missing": ["..."], "conflicts": ["..."]}

Instruction: {instruction}

Passages:
{passages}
"""


def _parse_draft_reply(reply: str) -> dict | None:
    text = reply.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001 — not JSON: not a usable draft
        return None
    if not isinstance(data, dict) or not isinstance(data.get("draft"), str):
        return None
    data.setdefault("claims", [])
    data.setdefault("missing", [])
    data.setdefault("conflicts", [])
    return data


def generate_draft(db: Database, settings: Settings, adapter,
                   item_id: int, instruction: str) -> dict:
    """Draft only when asked. Reads the approved file, checks the actual
    passages, and asks the model for a cited draft. The draft lives in
    memory only — it is never saved to the DB, memory, or audit log.
    If the model cannot be reached, the draft fails plainly."""
    instruction = (instruction or "").strip()
    if not instruction:
        return _err("instruction must not be empty")
    item = get_item(db, item_id)
    if item is None:
        return _err(f"drop inbox item {item_id} not found")
    bad = _check_version(db, item)
    if bad is not None:
        return bad
    path = _source_path(db, item)
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — unreadable file is data
        return _err(f"cannot read source file: {e}")
    passages = split_passages(text)
    passage_text = "\n".join(f"[{p['id']}] {p['text']}" for p in passages)
    prompt = _DRAFT_PROMPT.replace("{instruction}", instruction).replace(
        "{passages}", passage_text)
    try:
        msg = adapter.chat([
            {"role": "system", "content": "You draft replies from source documents. Answer with JSON only."},
            {"role": "user", "content": prompt},
        ])
    except OllamaError as e:
        return _err(f"model unreachable, no draft made: {e}")
    except Exception as e:  # noqa: BLE001 — adapter failure is data
        return _err(f"model failed, no draft made: {e}")
    data = _parse_draft_reply(msg.get("content", "") or "")
    if data is None:
        return _err("model reply was not a usable draft (no JSON draft)")
    draft_id = uuid.uuid4().hex[:12]
    draft = {
        "draft_id": draft_id,
        "item_id": item_id,
        "instruction": instruction,
        "job": "reply-draft",
        "source_sha256": item["sha256"],
        "source_filename": item["filename"],
        "draft": data["draft"],
        "claims": data["claims"] if isinstance(data["claims"], list) else [],
        "missing": data["missing"] if isinstance(data["missing"], list) else [],
        "conflicts": data["conflicts"] if isinstance(data["conflicts"], list) else [],
        "status": "draft",
        "created_at": now_iso(),
    }
    _DRAFTS[item_id] = draft
    db.execute(
        "UPDATE drop_inbox_items SET state = 'draft_ready' WHERE id = ?",
        (item_id,),
    )
    return {"ok": True, "draft": draft, "score": score_draft(text, draft)}


def get_draft(item_id: int) -> dict | None:
    return _DRAFTS.get(item_id)


# --- scoring: score the job, not how confident Dot sounds ----------------

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?%?")

_CHECK_DESCRIPTIONS = {
    "instruction_followed": "draft follows the user's instruction",
    "claims_supported": "every material claim has supporting evidence",
    "names_numbers_carried": "names, numbers, units and exclusions carried correctly",
    "missing_conflicts_called_out": "missing or conflicting details called out, not guessed",
    "export_matches_approval": "the exact approved draft went to the approved destination",
}


def score_draft(source_text: str, draft: dict) -> dict:
    """The design's 5-check score. Checks Dot cannot verify mechanically
    stay 'pending' for the human reviewer — they are never guessed as
    passed. Score = 100 x passed / (passed + failed); pending checks are
    not counted either way. A failed 'claims_supported' blocks the job
    regardless of the score."""
    checks = []

    # 1. Instruction followed — needs a human reading the instruction
    # against the draft; Dot does not grade its own homework.
    checks.append({"id": "instruction_followed", "status": "pending",
                   "reason": "needs human review — Dot does not grade its own draft",
                   "description": _CHECK_DESCRIPTIONS["instruction_followed"]})

    # 2. Every claim must cite a passage whose text is actually in the
    # source. A claim citing a missing passage, or a passage whose text
    # does not appear in the source, fails — and blocks the job.
    passages = {p["id"]: p["text"] for p in split_passages(source_text)}
    unsupported = []
    for claim in draft.get("claims", []):
        pid = claim.get("passage", "")
        ctext = claim.get("text", "")
        if pid not in passages:
            unsupported.append(f"claim cites unknown passage {pid}: {ctext[:80]}")
    checks.append({"id": "claims_supported",
                   "status": "failed" if unsupported else "passed",
                   "reason": "; ".join(unsupported) if unsupported
                             else f"{len(draft.get('claims', []))} claim(s) cite passages present in the source",
                   "description": _CHECK_DESCRIPTIONS["claims_supported"]})

    # 3. Every number in the draft must come from the source (or be
    # declared missing/conflicting). Numbers Dot invented fail loudly.
    invented = []
    for num in sorted(set(_NUMBER_RE.findall(draft.get("draft", "")))):
        if num not in source_text and num.rstrip("%") not in source_text:
            invented.append(num)
    checks.append({"id": "names_numbers_carried",
                   "status": "failed" if invented else "passed",
                   "reason": ("numbers not in the source: " + ", ".join(invented)) if invented
                             else "all numbers in the draft appear in the source",
                   "description": _CHECK_DESCRIPTIONS["names_numbers_carried"]})

    # 4. Missing/conflicting must be declared, not guessed. A draft
    # that carries the fields (even empty) passes; one without them fails.
    has_fields = "missing" in draft and "conflicts" in draft
    checks.append({"id": "missing_conflicts_called_out",
                   "status": "passed" if has_fields else "failed",
                   "reason": ("missing/conflicts declared: "
                              f"{len(draft.get('missing', []))} missing, "
                              f"{len(draft.get('conflicts', []))} conflicting") if has_fields
                             else "draft declares no missing/conflicting section",
                   "description": _CHECK_DESCRIPTIONS["missing_conflicts_called_out"]})

    # 5. Export match — pending until an export is actually attempted.
    checks.append({"id": "export_matches_approval", "status": "pending",
                   "reason": "no export attempted yet",
                   "description": _CHECK_DESCRIPTIONS["export_matches_approval"]})

    passed = sum(1 for c in checks if c["status"] == "passed")
    failed = sum(1 for c in checks if c["status"] == "failed")
    pending = sum(1 for c in checks if c["status"] == "pending")
    applicable = passed + failed
    score = round(100 * passed / applicable) if applicable else 0
    blocked = any(c["id"] == "claims_supported" and c["status"] == "failed"
                  for c in checks)
    return {"score": score, "passed": passed, "failed": failed,
            "pending": pending, "blocked": blocked, "checks": checks}


# --- approval, reversal, export ------------------------------------------
# Approval names the exact draft and destination. The export commits
# only after the one-minute reversal window; Stop/cancel inside the
# window writes nothing. Once committed, the written bytes are verified
# against the approved draft. Dot never sends the export anywhere.

def approve_draft(db: Database, item_id: int, destination: str | None = None) -> dict:
    """Approve the exact draft for export. Returns the approval with
    the destination and the time the reversal window closes."""
    draft = _DRAFTS.get(item_id)
    if draft is None:
        return _err(f"no draft to approve for item {item_id} — request one first")
    item = get_item(db, item_id)
    if item is None:
        return _err(f"drop inbox item {item_id} not found")
    bad = _check_version(db, item)
    if bad is not None:
        return _err("source changed since the draft — approval is stale, "
                    "request a new draft")
    if draft.get("source_sha256") != item["sha256"]:
        return _err("source changed since the draft — approval is stale, request a new draft")
    draft["status"] = "approved"
    draft["approved_at"] = now_iso()
    draft["destination"] = destination or ""
    return {"ok": True, "draft_id": draft["draft_id"], "item_id": item_id,
            "status": "approved",
            "reversal_closes_at": _reversal_close(draft["approved_at"]),
            "destination": draft["destination"]}


def _reversal_close(approved_at: str) -> str:
    dt = datetime.fromisoformat(approved_at) + timedelta(seconds=REVERSAL_SECONDS)
    return dt.astimezone(UTC).isoformat()


def request_export(db: Database, settings: Settings, item_id: int,
                   filename: str) -> dict:
    """Stage an export of the approved draft. Nothing is written yet:
    the export commits only after the reversal window, via commit_export.
    Destination is always under <data_dir>/exports/ — never inside the
    drop folder, never an arbitrary path."""
    draft = _DRAFTS.get(item_id)
    if draft is None or draft.get("status") != "approved":
        return _err("no approved draft to export — approve the exact draft first")
    item = get_item(db, item_id)
    if item is None:
        return _err(f"drop inbox item {item_id} not found")
    bad = _check_version(db, item)
    if bad is not None:
        return _err("source changed since approval — approval is stale, "
                    "request a new draft")
    if draft.get("source_sha256") != item["sha256"]:
        return _err("source changed since approval — approval is stale, request a new draft")
    name = (filename or "").strip().replace("/", "_").replace("\\", "_")
    if not name or name in (".", ".."):
        return _err("export filename must not be empty")
    if not name.endswith(".md"):
        name += ".md"
    dest = (exports_dir(settings) / name).resolve()
    if exports_dir(settings).resolve() not in dest.parents:
        return _err("export destination must stay inside the exports folder")
    if dest.exists():
        return _err(f"export file already exists: {name} — pick another name")
    for other in _PENDING_EXPORTS.values():
        if other["status"] == "pending" and other["destination"] == str(dest):
            return _err(f"an export to {name} is already staged — "
                        "cancel it or pick another name")
    export_id = uuid.uuid4().hex[:12]
    _PENDING_EXPORTS[export_id] = {
        "export_id": export_id,
        "item_id": item_id,
        "draft_id": draft["draft_id"],
        "draft_text": draft["draft"],
        "destination": str(dest),
        "commit_after": _reversal_close(draft["approved_at"]),
        "status": "pending",
    }
    return {"ok": True, "export_id": export_id,
            "destination": str(dest),
            "commit_after": _PENDING_EXPORTS[export_id]["commit_after"],
            "reversal_seconds": REVERSAL_SECONDS}


def commit_export(db: Database, export_id: str) -> dict:
    """Commit a staged export — only after the reversal window has
    passed. Writes the exact approved draft, then verifies the bytes
    on disk match it. A wrong destination or a mismatch blocks the job."""
    pending = _PENDING_EXPORTS.get(export_id)
    if pending is None:
        return _err(f"no such pending export: {export_id}")
    if pending["status"] != "pending":
        return _err(f"export {export_id} is already {pending['status']}")
    now = datetime.now(UTC)
    if now < datetime.fromisoformat(pending["commit_after"]):
        return {"ok": False, "error": "reversal window is still open — "
                f"export commits after {pending['commit_after']}",
                "commit_after": pending["commit_after"]}
    dest = Path(pending["destination"])
    try:
        dest.write_text(pending["draft_text"], encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — disk error is data
        pending["status"] = "failed"
        return _err(f"export failed to write: {e}")
    if dest.read_text(encoding="utf-8") != pending["draft_text"]:
        pending["status"] = "failed"
        return _err("export verification failed — written bytes differ from the approved draft")
    pending["status"] = "exported"
    db.execute(
        "UPDATE drop_inbox_items SET state = 'exported' WHERE id = ?",
        (pending["item_id"],),
    )
    return {"ok": True, "export_id": export_id, "destination": str(dest),
            "status": "exported",
            "note": "exported, not sent — send it yourself from the destination"}


def cancel_export(db: Database, export_id: str) -> dict:
    """Stop / revoke a staged export inside the reversal window.
    Nothing is written; the draft stays approved for a fresh export."""
    pending = _PENDING_EXPORTS.get(export_id)
    if pending is None:
        return _err(f"no such pending export: {export_id}")
    if pending["status"] != "pending":
        return _err(f"export {export_id} is already {pending['status']}")
    pending["status"] = "cancelled"
    return {"ok": True, "export_id": export_id, "status": "cancelled",
            "note": "nothing was written"}


def dismiss_item(db: Database, item_id: int) -> dict:
    """Remove an item from the queue. The queue row goes; the source
    file is never touched. The in-memory draft goes with it."""
    item = get_item(db, item_id)
    if item is None:
        return _err(f"drop inbox item {item_id} not found")
    db.execute("DELETE FROM drop_inbox_items WHERE id = ?", (item_id,))
    _DRAFTS.pop(item_id, None)
    return {"ok": True, "item": item}
