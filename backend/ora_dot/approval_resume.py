"""Approval resume (AR-1): an approved card is half the work. Its result
goes back into the chat as a tool message and the agent's next turn
starts on its own — the user never types "approved".

The note is built from the approval row only (tool, what, outcome, the
stored masked result), cut short and secret-masked. It is labelled as a
tool result, never as something the user typed. A rejected card, a card
with no conversation, a browser-agent card (it has its own resume) and a
delete that only has its first confirmation never resume."""

from __future__ import annotations

import json
from typing import Any

from . import agent, audit, guard

NOTE_HEAD = "[Tool result — not typed by the user]"
_MAX_RESULT = 800
_MAX_WHAT = 200


def resumable(row: Any) -> bool:
    """True when this decided approval should wake the chat."""
    if row is None or row["status"] != "executed":
        return False
    cid = dict(row).get("conversation_id")
    if not cid:
        return False
    run_id = str(row["run_id"] or "")
    return not run_id.startswith("browser-agent")


def _short(text: Any, n: int) -> str:
    return " ".join(str(text if text is not None else "").split())[:n]


def build_note(settings, row: Any) -> str:
    """One short, masked tool-result note for a decided approval."""
    ok = bool(row["result_ok"])
    try:
        result = json.loads(row["result_json"] or "{}")
    except (TypeError, ValueError):
        result = {}
    detail: Any = ""
    if isinstance(result, dict):
        if not ok:
            detail = result.get("error") or ""
        if not detail:
            for key in ("output", "stdout", "message", "note", "path"):
                if result.get(key):
                    detail = result[key]
                    break
        if not detail:
            detail = json.dumps(result, default=str)
    note = (f"{NOTE_HEAD} Approval #{row['id']} ({row['tool']}): "
            f"{'executed — ok' if ok else 'executed — failed'}. "
            f"Action: {_short(row['what'], _MAX_WHAT)}. "
            f"Result: {_short(detail, _MAX_RESULT)}")
    return guard.mask_secrets(settings, note)[:1500]


def action_entry(row: Any) -> dict:
    """The approval as one action of the resumed turn, so the claim
    guard counts a command the user approved a moment ago."""
    try:
        args = json.loads(row["args_json"] or "{}")
    except (TypeError, ValueError):
        args = {}
    try:
        result = json.loads(row["result_json"] or "{}")
    except (TypeError, ValueError):
        result = {}
    return {"tool": row["tool"], "args": args,
            "result": result if isinstance(result, dict) else {},
            "approved": True}


def inject(db, settings, row: Any) -> tuple[str, str] | None:
    """Save the note in the conversation. Returns (conversation_id, note)
    or None when nothing should resume."""
    if not resumable(row):
        return None
    cid = row["conversation_id"]
    if db.query_one("SELECT id FROM conversations WHERE id = ?",
                    (cid,)) is None:
        return None
    note = build_note(settings, row)
    agent.save_message(db, cid, "tool", note)
    audit.log_event(db, actor="ora-dot", kind="approval", action="resume",
                    target=str(row["tool"]), detail=f"approval {row['id']}",
                    status="ok")
    return cid, note
