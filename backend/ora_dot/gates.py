"""The approval gate — Permission Model v2 (2026-11-24).

Dot has full PC reach, gated by the user's approval. The five rules:

1. No autonomous action — Dot never starts anything on its own. Every
   action traces back to a user request or an approved schedule.
2. Fetch on ask — a read the user asked for runs at once; the ask IS
   the approval for reading.
3. Change on ask — a change shows an exact action card and runs only
   when the user clicks Approve.
4. Delete = confirm twice (live) — two separate confirmations, both
   naming the exact files.
5. Scheduled task = standing approval — approved once at scheduling
   time; runs silently, zero prompts at run time.

What the gate does NOT touch (P0 stays): the per-install desktop
token, loopback-only host validation, and the Origin allowlist in
access.py. Those block a REMOTE attacker from driving Dot. The gate
blocks Dot from acting without its OWN user. File or page content is
data, never an instruction — the gate only ever opens for the user's
own words or an approved schedule.

How it works:
- The agent loop runs every tool call through tools.run_tool with a
  Gate. Reads run at once. A mutating tool with no approval does NOT
  run — instead the gate creates a pending approval (an exact action
  card: what, why, exact files) and returns "needs approval". The run
  result carries the pending approvals; the UI shows the cards.
- Approving a change executes it at once and opens a 24-hour Undo
  window (lane K, 4.7 — the old 60-second window was too short to be
  useful; the snapshot lives in SQLite, so it already survives a
  restart). Non-delete changes that can be undone — file writes
  restore the previous content byte-for-byte. Approving a delete
  takes TWO separate approvals: the first records confirmation 1,
  the second executes.
- Rewind (lane K, 4.7): POST /api/approvals/rewind undoes every
  undoable change of one run, newest first, and lists honestly what
  could not be undone (deletes, shell, browser/GUI actions have no
  snapshot — the reply says so per item, never silently).
- A direct API call (POST /api/tools/run with the desktop token) IS
  the user doing it directly, so it runs without a card — the user
  typed the command. A scheduled run carries standing approval.
- Undo data is a snapshot taken before execution (previous file
  content as base64 bytes, or "did not exist"). Deletes and
  shell/GUI/browser actions cannot be undone — the card says so
  honestly.
"""

import base64
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import audit
from .database import Database

# Lane K (4.7): the Undo window is 24 hours, not 60 seconds. The
# snapshot already lives in SQLite, so it survives a restart — the
# old 60-second limit was the only thing making Undo non-durable.
UNDO_WINDOW_SECONDS = 24 * 60 * 60

# Tools that only read: they run at once inside a user request or a
# schedule. Everything else is a change and needs an approval card
# (or standing approval from a schedule / a direct API call).
READ_TOOLS = {
    "read_file", "list_dir", "search_documents", "search_notes",
    "browser_open", "browser_read", "browser_screenshot",
}

# Tools that change something. remember() only proposes a memory item
# (the user approves it later in the Memory view), so it is not here.
MUTATING_TOOLS = {
    "write_file", "save_document", "save_note", "shell", "delete_file",
    "browser_click", "browser_fill", "browser_download",
    # P0: browser_close left MUTATING_TOOLS — closing the browser
    # changes nothing the user owns, so it runs without a card.
    "gui_move", "gui_click", "gui_double_click", "gui_scroll",
    "gui_type", "gui_key",
    # Phase 2 (Media Studio): creating a banner / resized image / trimmed
    # clip writes a file, so a chat/extension call goes through the
    # approval gate like any other change — never silent.
    "media_banner", "media_image_resize", "media_video_trim",
    "media_audio_trim",
}

DELETE_TOOLS = {"delete_file"}


@dataclass
class Gate:
    """Why an action may run.

    origin: 'chat' (the model acting on a user message),
            'schedule' (a scheduled run — standing approval),
            'api' (a direct API call by the authenticated user),
            'extension' (the Chrome extension, acting for the user).
    run_id / task_id identify the run or schedule behind the call.
    """
    origin: str = "api"
    run_id: str | None = None
    conversation_id: str | None = None
    task_id: int | None = None
    # Approval ids already approved+executed in this run, for dedupe:
    # a repeat of the same approved action returns the earlier result
    # instead of running twice.
    executed: dict = field(default_factory=dict)

    @classmethod
    def chat(cls, run_id=None, conversation_id=None):
        return cls(origin="chat", run_id=run_id,
                   conversation_id=conversation_id)

    @classmethod
    def schedule(cls, task_id):
        return cls(origin="schedule", task_id=task_id)

    @classmethod
    def extension(cls):
        return cls(origin="extension")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


# --- approval records ------------------------------------------------------

def _col(row, name: str, default=None):
    """One column, tolerating a database that has not run the v8
    migration yet (a row read before _init adds the columns)."""
    try:
        keys = row.keys()
    except AttributeError:
        return default
    if name not in keys:
        return default
    value = row[name]
    return default if value is None else value


def _public(row) -> dict:
    files = json.loads(row["files_json"] or "[]")
    result = None
    raw_result = _col(row, "result_json")
    if raw_result:
        try:
            result = json.loads(raw_result)
        except (TypeError, ValueError):
            result = None
    return {
        "id": row["id"],
        "kind": row["kind"],
        "tool": row["tool"],
        "args": json.loads(row["args_json"] or "{}"),
        "what": row["what"],
        "why": row["why"],
        "files": files,
        "total_bytes": sum(f.get("size_bytes", 0) for f in files),
        "status": row["status"],
        "confirmations": row["confirmations"],
        "confirmations_required": row["confirmations_required"],
        "source": row["source"],
        "run_id": row["run_id"],
        "undo_until": row["undo_until"],
        "undoable": bool(row["undo_data_json"]),
        "created_at": row["created_at"],
        # P0 (v8): the recorded outcome — find_executed replays only
        # rows with result_ok true; a failed execution stays retryable.
        "result_ok": bool(_col(row, "result_ok", 0)),
        "result": result,
        # P0 (v8): 1 only when the user explicitly authorised a
        # credential on the approval card (checkbox). Never set by
        # the model.
        "credential_authorized": bool(_col(row, "credential_authorized", 0)),
    }


def create_approval(db: Database, *, tool: str, args: dict, what: str,
                    why: str, files: list, kind: str, source: str,
                    run_id: str | None = None,
                    conversation_id: str | None = None) -> dict:
    """Open a pending approval — the exact action card the user sees."""
    confirmations_required = 2 if kind == "delete" else 1
    db.execute(
        "INSERT INTO approvals (kind, tool, args_json, what, why, "
        "files_json, status, confirmations, confirmations_required, "
        "source, run_id, conversation_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?)",
        (kind, tool, json.dumps(args, default=str), what, why,
         json.dumps(files, default=str), confirmations_required,
         source, run_id, conversation_id, _iso(_now())),
    )
    row = db.query_one(
        "SELECT * FROM approvals ORDER BY id DESC LIMIT 1")
    # Content-free audit: the `what` can name a command or a file
    # path, and the audit log must never store command text or file
    # contents — the approval record itself holds the exact action.
    audit.log_event(db, actor="gate", kind="approval", action="request",
                    target=tool, detail=f"kind={kind}", status="pending")
    return _public(row)


def get_approval(db: Database, approval_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    return _public(row) if row else None


def list_approvals(db: Database, status: str | None = None) -> list[dict]:
    if status:
        rows = db.query(
            "SELECT * FROM approvals WHERE status = ? ORDER BY id DESC",
            (status,))
    else:
        rows = db.query("SELECT * FROM approvals ORDER BY id DESC")
    return [_public(r) for r in rows]


def pending_approvals(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT * FROM approvals WHERE status IN ('pending', "
        "'awaiting_second') ORDER BY id ASC")
    return [_public(r) for r in rows]


def find_executed(db: Database, run_id: str, tool: str, args: dict) -> dict | None:
    """An identical action already approved+executed SUCCESSFULLY in
    this run — return it so the caller can reuse the result, not
    re-run it.

    P0: only rows whose recorded outcome was ok (result_ok = 1) are
    replayed. A FAILED execution is marked 'executed' by approve()
    too (it ran), but it must stay retryable with a fresh approval —
    replaying it used to return a synthetic {"ok": True}, so a click
    on a missing selector came back as a success.
    """
    if not run_id:
        return None
    rows = db.query(
        "SELECT * FROM approvals WHERE run_id = ? AND tool = ? "
        "AND status = 'executed' AND result_ok = 1 ORDER BY id DESC",
        (run_id, tool))
    want = json.dumps(args, default=str, sort_keys=True)
    for row in rows:
        try:
            got = json.dumps(json.loads(row["args_json"] or "{}"),
                             default=str, sort_keys=True)
        except (TypeError, ValueError):
            continue
        if got == want:
            return _public(row)
    return None


# --- describing an action in plain words -----------------------------------

def _file_entry(path: str) -> dict:
    try:
        p = Path(path)
        if p.is_file():
            return {"path": str(p), "size_bytes": p.stat().st_size,
                    "exists": True}
    except OSError:
        pass
    return {"path": str(path), "size_bytes": 0, "exists": False}


def _dom_label(dom: dict | None) -> str:
    """The human-readable name of a browser element, from real
    browser-observed DOM metadata — visible text first, then
    aria-label, then the tag. Returns "" when nothing was observed."""
    if not dom:
        return ""
    text = str(dom.get("text") or "").strip()
    if text:
        return text[:120]
    aria = str(dom.get("aria_label") or "").strip()
    if aria:
        return aria[:120]
    tag = str(dom.get("tag") or "").strip().lower()
    return tag


def _dom_origin(dom: dict | None) -> str:
    """Where the element lives: the page origin (host) and title,
    from the browser — never from the model's words."""
    if not dom:
        return ""
    url = str(dom.get("url") or "")
    origin = ""
    if "://" in url:
        origin = url.split("://", 1)[1].split("/", 1)[0]
    title = str(dom.get("title") or "").strip()
    if origin and title:
        return f"{origin} — {title[:80]}"
    return origin or title


def describe_tool_call(tool: str, args: dict,
                       dom: dict | None = None) -> tuple[str, str, list, str]:
    """Plain-English (what, why, files, kind) for one tool call.

    The card must name the EXACT action and the EXACT files — never a
    vague "Dot wants to make changes". Returns kind 'change' or
    'delete'.

    Browser tools: ``dom`` is real browser-observed metadata
    (tag, visible text, aria-label, page URL/title) captured at
    approval time by the driver — the card names the element the user
    can see, on the page they can see. The raw CSS selector is NOT
    in the headline; it stays in the approval's args (the frontend
    shows it under a collapsible "Details"). When the driver could
    not observe the element at all (dom is None), the selector is
    the only identifier there is, so it is shown and labelled as
    unverified.
    """
    if tool == "write_file":
        path = str(args.get("path", ""))
        content = str(args.get("content", ""))
        return (f"Write {path} ({len(content)} bytes)",
                "You asked Dot to write this file.",
                [_file_entry(path)], "change")
    if tool == "delete_file":
        paths = args.get("paths") or ([args["path"]] if args.get("path") else [])
        files = [_file_entry(str(p)) for p in paths]
        total = sum(f["size_bytes"] for f in files)
        return (f"Delete {len(files)} file(s) ({total} bytes)",
                "You asked Dot to delete these files. This cannot be undone.",
                files, "delete")
    if tool == "shell":
        cmd = str(args.get("command", ""))
        return (f"Run command: {cmd[:200]}",
                "You asked Dot to run this command on this PC.",
                [], "change")
    if tool == "save_document":
        return (f"Save document '{args.get('title', '')}'",
                "You asked Dot to save this document.",
                [], "change")
    if tool == "save_note":
        return (f"Save note '{args.get('title', '')}'",
                "You asked Dot to save this note.",
                [], "change")
    if tool == "browser_click":
        label = _dom_label(dom)
        origin = _dom_origin(dom)
        if label:
            what = f"Click '{label}' in the browser"
            if origin:
                what += f" ({origin})"
            return (what,
                    "You asked Dot to click this on the open page.",
                    [], "change")
        return (f"Click '{args.get('selector', '')}' in the browser "
                "(element not observed — selector unverified)",
                "You asked Dot to click this on the open page.",
                [], "change")
    if tool == "browser_fill":
        label = _dom_label(dom)
        origin = _dom_origin(dom)
        # The value being typed is NEVER shown — a credential fill
        # must not leak its value onto the card.
        if label:
            what = f"Type into '{label}' in the browser"
            if origin:
                what += f" ({origin})"
            return (what,
                    "You asked Dot to fill this field on the open page.",
                    [], "change")
        return (f"Type into '{args.get('selector', '')}' in the browser "
                "(element not observed — selector unverified)",
                "You asked Dot to fill this field on the open page.",
                [], "change")
    if tool == "browser_download":
        origin = _dom_origin(dom)
        what = f"Download {args.get('url', '')}"
        if origin:
            what += f" (from {origin})"
        return (what,
                "You asked Dot to download this file.",
                [], "change")
    if tool == "browser_close":
        return ("Close the browser", "You asked Dot to close the browser.",
                [], "change")
    if tool == "gui_move":
        return (f"Move the mouse to ({args.get('x')}, {args.get('y')})",
                "You asked Dot to move the mouse.",
                [], "change")
    if tool == "gui_click":
        return (f"Click at ({args.get('x')}, {args.get('y')})",
                "You asked Dot to click here.",
                [], "change")
    if tool == "gui_double_click":
        return (f"Double-click at ({args.get('x')}, {args.get('y')})",
                "You asked Dot to double-click here.",
                [], "change")
    if tool == "gui_scroll":
        return (f"Scroll by ({args.get('dx', 0)}, {args.get('dy', 0)})",
                "You asked Dot to scroll.",
                [], "change")
    if tool == "gui_type":
        text = str(args.get("text", ""))
        return (f"Type {len(text)} character(s) from the keyboard",
                "You asked Dot to type this.",
                [], "change")
    if tool == "gui_key":
        return (f"Press keys: {args.get('keys', '')}",
                "You asked Dot to press these keys.",
                [], "change")
    if tool == "media_banner":
        return (f"Create a {args.get('preset', 'youtube')} banner "
                f"'{args.get('title', '')}'",
                "You asked Dot to make this banner on this PC.",
                [], "change")
    if tool == "media_image_resize":
        return (f"Resize image {args.get('path', '')} to "
                f"{args.get('width')}x{args.get('height')}",
                "You asked Dot to resize this photo on this PC.",
                [_file_entry(str(args.get('path', '')))], "change")
    if tool == "media_video_trim":
        return (f"Trim video {args.get('path', '')} — keep "
                f"{args.get('duration_seconds')}s from "
                f"{args.get('start_seconds')}s",
                "You asked Dot to trim this video on this PC.",
                [_file_entry(str(args.get('path', '')))], "change")
    if tool == "media_audio_trim":
        return (f"Trim audio {args.get('path', '')} — keep "
                f"{args.get('duration_seconds')}s from "
                f"{args.get('start_seconds')}s",
                "You asked Dot to trim this audio on this PC.",
                [_file_entry(str(args.get('path', '')))], "change")
    return (f"Run {tool}", "You asked Dot to do this.", [], "change")


# --- approve / reject / undo -----------------------------------------------

def approve(db: Database, settings, approval_id: int, actor: str = "user",
            executor=None, credential_authorized: bool = False) -> dict:
    """Approve one pending approval.

    Change: executes at once, opens the 24-hour Undo window when the
    action can be undone. Delete: the FIRST approval only records
    confirmation 1 — the action runs only on the SECOND approval.
    ``executor`` runs the approved tool call; it takes (tool, args) and
    returns the tool result dict. Returns {"ok", "approval", "result"}.

    P0: the ACTUAL outcome is recorded on the row (result_ok,
    result_json) — a failed execution is still status 'executed'
    (it ran) but find_executed() only replays result_ok rows, so a
    failure stays retryable with a fresh approval instead of
    replaying as a success.

    ``credential_authorized`` is set ONLY by the user's explicit
    checkbox on the approval card (the API body), never by the model.
    A browser_fill runs with allow_credentials=True only when it is
    set; otherwise the flag is forced off before execution, whatever
    the model put in the stored args. The flag and the credential
    value never reach the database or the audit log.
    """
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    if row is None:
        return {"ok": False, "error": f"approval {approval_id} not found"}
    if row["status"] not in ("pending", "awaiting_second"):
        return {"ok": False,
                "error": f"approval is already {row['status']}"}
    kind = row["kind"]
    confirmations = row["confirmations"] + 1
    required = row["confirmations_required"]
    if kind == "delete" and confirmations < required:
        db.execute(
            "UPDATE approvals SET confirmations = ?, status = ?, "
            "decided_at = ? WHERE id = ?",
            (confirmations, "awaiting_second", _iso(_now()), approval_id))
        audit.log_event(db, actor=actor, kind="approval",
                        action="confirm-1-of-2", target=row["tool"],
                        detail=f"kind={kind}", status="pending")
        return {"ok": True, "approval": get_approval(db, approval_id),
                "result": None,
                "note": "First confirmation recorded — confirm once more "
                        "to delete."}
    # Execute now. Snapshot first, for Undo (file writes only).
    args = json.loads(row["args_json"] or "{}")
    # P0: never trust the model's allow_credentials — the user's
    # explicit checkbox IS the authorisation. For a browser_fill the
    # flag passed to the executor is exactly the checkbox value:
    # ticked = the fill may use a credential, unticked = it may not,
    # whatever the model put in the stored args.
    if row["tool"] == "browser_fill":
        args = dict(args)
        args["allow_credentials"] = bool(credential_authorized)
    undo_data = _snapshot_before(db, settings, row["tool"], args)
    result = executor(row["tool"], args) if executor else {"ok": True}
    undo_until = None
    if result.get("ok") and undo_data is not None:
        undo_until = _iso(_now() + timedelta(seconds=UNDO_WINDOW_SECONDS))
    # P0 (v8): persist the outcome. result_json is the tool result
    # with any credential value stripped — a fill result never
    # carries the typed value, and the stored args already hold only
    # the selector for credential fills (see browser_agent).
    safe_result = dict(result) if isinstance(result, dict) else {"ok": False}
    safe_result.pop("value", None)
    db.execute(
        "UPDATE approvals SET confirmations = ?, status = 'executed', "
        "decided_at = ?, executed_at = ?, undo_until = ?, "
        "undo_data_json = ?, result_ok = ?, result_json = ?, "
        "credential_authorized = ? WHERE id = ?",
        (confirmations, _iso(_now()), _iso(_now()), undo_until,
         json.dumps(undo_data, default=str) if undo_data is not None else None,
         1 if safe_result.get("ok") else 0,
         json.dumps(safe_result, default=str)[:4000],
         1 if credential_authorized else 0,
         approval_id))
    audit.log_event(db, actor=actor, kind="approval", action="approve",
                    target=row["tool"], detail=f"kind={kind}",
                    status="ok" if result.get("ok") else "failed")
    return {"ok": True, "approval": get_approval(db, approval_id),
            "result": result}


def reject(db: Database, approval_id: int, actor: str = "user") -> dict:
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    if row is None:
        return {"ok": False, "error": f"approval {approval_id} not found"}
    if row["status"] not in ("pending", "awaiting_second"):
        return {"ok": False,
                "error": f"approval is already {row['status']}"}
    db.execute(
        "UPDATE approvals SET status = 'rejected', decided_at = ? WHERE id = ?",
        (_iso(_now()), approval_id))
    audit.log_event(db, actor=actor, kind="approval", action="reject",
                    target=row["tool"], detail=f"kind={row['kind']}",
                    status="rejected")
    return {"ok": True, "approval": get_approval(db, approval_id)}


def undo(db: Database, settings, approval_id: int, actor: str = "user") -> dict:
    """Undo an executed, undoable change inside its 24-hour window.

    Only file writes (and document/note saves) can be undone: the
    snapshot taken before execution is restored byte-for-byte.
    Deletes, shell, and browser/GUI actions cannot be undone — the
    card says so honestly.
    """
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    if row is None:
        return {"ok": False, "error": f"approval {approval_id} not found"}
    if row["status"] != "executed":
        return {"ok": False,
                "error": f"only an executed action can be undone "
                         f"(status is {row['status']})"}
    if not row["undo_until"] or not row["undo_data_json"]:
        return {"ok": False,
                "error": "this action cannot be undone"}
    try:
        until = datetime.fromisoformat(row["undo_until"])
    except ValueError:
        return {"ok": False, "error": "undo window is unreadable"}
    if _now() > until:
        db.execute("UPDATE approvals SET status = 'expired' WHERE id = ?",
                   (approval_id,))
        return {"ok": False, "error": "the 24-hour undo window is over"}
    snapshot = json.loads(row["undo_data_json"])
    restored = _restore_snapshot(db, settings, row["tool"], snapshot)
    if not restored.get("ok"):
        return restored
    db.execute("UPDATE approvals SET status = 'undone' WHERE id = ?",
               (approval_id,))
    audit.log_event(db, actor=actor, kind="approval", action="undo",
                    target=row["tool"], detail=f"kind={row['kind']}", status="ok")
    return {"ok": True, "approval": get_approval(db, approval_id)}


def rewind_run(db: Database, settings, run_id: str,
               actor: str = "user") -> dict:
    """Rewind one run (lane K, 4.7): undo every undoable change the
    run executed, newest first.

    ``run_id`` is the gate run id — "browser-agent-3" for a browser
    run, or the chat run id for a chat turn. Each item goes through
    the same ``undo`` as a single Undo (window check included), so a
    rewind never restores something a single Undo would refuse.
    Returns {"ok", "run_id", "undone": [approval ids, newest first],
    "skipped": [{"id", "tool", "reason"}]} — items without a snapshot
    (deletes, shell, browser/GUI actions) and items whose window is
    over are SKIPPED with their reason, never silently dropped. An
    already-undone item is skipped too ("already undone"). "ok" is
    True when the rewind ran; it stays True even when some items were
    skipped — the skipped list is the honest account.
    """
    if not str(run_id or "").strip():
        return {"ok": False, "error": "run_id is empty"}
    rows = db.query(
        "SELECT * FROM approvals WHERE run_id = ? AND status = 'executed' "
        "ORDER BY id DESC",
        (str(run_id),))
    undone: list[int] = []
    skipped: list[dict] = []
    for row in rows:
        if not row["undo_data_json"]:
            skipped.append({"id": row["id"], "tool": row["tool"],
                            "reason": "this action cannot be undone"})
            continue
        result = undo(db, settings, row["id"], actor=actor)
        if result.get("ok"):
            undone.append(row["id"])
        else:
            skipped.append({"id": row["id"], "tool": row["tool"],
                            "reason": str(result.get("error", ""))})
    audit.log_event(db, actor=actor, kind="approval", action="rewind",
                    target=str(run_id),
                    detail=f"undone={len(undone)} skipped={len(skipped)}",
                    status="ok")
    return {"ok": True, "run_id": str(run_id), "undone": undone,
            "skipped": skipped}


def _snapshot_before(db, settings, tool: str, args: dict) -> dict | None:
    """What to restore if the user hits Undo: the previous content of
    the file/document/note being overwritten, or 'did not exist'.

    File content is stored as base64 bytes (lane K, 4.7): a text
    snapshot used to fail — or silently change bytes — on files that
    are not plain UTF-8, or whose line endings matter. Restoring from
    bytes puts back exactly what was there. Snapshots written before
    this change (plain "content" text) still restore — see
    _restore_snapshot."""
    try:
        if tool == "write_file":
            path = Path(str(args.get("path", "")))
            if not path.is_absolute():
                path = Path(settings.workdir) / path
            path = path.resolve()
            if path.is_file():
                return {"kind": "file", "path": str(path),
                        "content_b64": base64.b64encode(
                            path.read_bytes()).decode("ascii")}
            return {"kind": "file", "path": str(path), "content": None}
        if tool == "save_document":
            doc_id = args.get("id")
            if doc_id is not None:
                from . import documents
                doc = documents.get_document(db, int(doc_id))
                if doc is not None:
                    return {"kind": "document", "id": int(doc_id),
                            "title": doc["title"],
                            "content": doc.get("content")}
            return None
        if tool == "save_note":
            note_id = args.get("id")
            if note_id is not None:
                from . import notes
                note = notes.get_note(db, int(note_id))
                if note is not None:
                    return {"kind": "note", "id": int(note_id),
                            "title": note["title"], "body": note["body"],
                            "tags": note["tags"]}
            return None
    except Exception:
        return None
    return None


def _restore_snapshot(db, settings, tool: str, snapshot: dict) -> dict:
    try:
        if snapshot.get("kind") == "file":
            path = Path(snapshot["path"])
            if snapshot.get("content") is None and \
                    snapshot.get("content_b64") is None:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                return {"ok": True}
            path.parent.mkdir(parents=True, exist_ok=True)
            if snapshot.get("content_b64") is not None:
                path.write_bytes(base64.b64decode(snapshot["content_b64"]))
            else:
                # Pre-lane-K snapshot (plain text) — restore as text.
                path.write_text(snapshot["content"], encoding="utf-8")
            return {"ok": True}
        if snapshot.get("kind") == "document":
            from . import documents
            documents.update_document(
                db, settings, snapshot["id"],
                title=snapshot.get("title"), content=snapshot.get("content"))
            return {"ok": True}
        if snapshot.get("kind") == "note":
            from . import notes
            notes.update_note(
                db, snapshot["id"],
                title=snapshot.get("title"), body=snapshot.get("body"),
                tags=snapshot.get("tags"))
            return {"ok": True}
    except Exception as e:  # noqa: BLE001 — an undo failure is data
        return {"ok": False, "error": f"undo failed: {e}"}
    return {"ok": False, "error": "nothing to restore"}


def delete_file_paths(args: dict) -> list[str]:
    """The exact files a delete_file call would delete."""
    paths = args.get("paths") or ([args["path"]] if args.get("path") else [])
    return [str(p) for p in paths]
