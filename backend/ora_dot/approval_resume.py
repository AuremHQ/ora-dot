"""Approval resume (AR-1): an approved card is half the work. Its result
goes back into the chat as a tool message and the agent's next turn
starts on its own — the user never types "approved".

The note carries the ORIGINAL user task (last user message before the
card), the outcome and the stored masked result, cut short and
secret-masked, plus one instruction: answer in chat, never re-open the
same card. It is labelled as a tool result, never as something the
user typed. A REJECTED card resumes too (2026-12-17, log #106: reject
ke baad koi reply hi nahi aata tha) — the model answers in chat
instead of going silent. A card with no conversation, a browser-agent
card (it has its own resume) and a delete that only has its first
confirmation never resume."""

from __future__ import annotations

import json
from typing import Any

from . import agent, audit, guard

NOTE_HEAD = "[Tool result — not typed by the user]"
_MAX_RESULT = 600
_MAX_WHAT = 200
_MAX_TASK = 300


def resumable(row: Any) -> bool:
    """True when this decided approval should wake the chat."""
    if row is None or row["status"] not in ("executed", "rejected"):
        return False
    cid = dict(row).get("conversation_id")
    if not cid:
        return False
    run_id = str(row["run_id"] or "")
    return not run_id.startswith("browser-agent")


def _short(text: Any, n: int) -> str:
    return " ".join(str(text if text is not None else "").split())[:n]


def _original_task(db, cid: str, row: Any) -> str:
    """Card se pehle wala asli user task — note ka pehla hissa, taaki
    model ko yaad rahe kaam kya manga gaya tha (sirf tool result par
    reply template/raw JSON ban jata tha)."""
    created = str(dict(row).get("created_at") or "")
    found = None
    if created:
        found = db.query_one(
            "SELECT content FROM messages WHERE conversation_id = ? "
            "AND role = 'user' AND created_at <= ? "
            "ORDER BY id DESC LIMIT 1", (cid, created))
    if found is None:
        found = db.query_one(
            "SELECT content FROM messages WHERE conversation_id = ? "
            "AND role = 'user' ORDER BY id DESC LIMIT 1", (cid,))
    return _short(found["content"], _MAX_TASK) if found else ""


def build_note(settings, row: Any, task: str = "",
               reason: str | None = None) -> str:
    """One short, masked tool-result note for a decided approval."""
    rejected = row["status"] == "rejected"
    ok = bool(row["result_ok"]) and not rejected
    try:
        result = json.loads(row["result_json"] or "{}")
    except (TypeError, ValueError):
        result = {}
    detail: Any = ""
    if isinstance(result, dict):
        if not ok and not rejected:
            detail = result.get("error") or ""
        if not detail:
            for key in ("output", "stdout", "message", "note", "path"):
                if result.get(key):
                    detail = result[key]
                    break
        if not detail and result:
            detail = json.dumps(result, default=str)
    if rejected:
        outcome = "rejected by the user — NOT executed"
        detail = _short(reason, 300) or "no reason given"
    else:
        outcome = "executed — ok" if ok else "executed — failed"
    note = (f"{NOTE_HEAD} Approval #{row['id']} ({row['tool']}): "
            f"{outcome}. "
            + (f"Original user task: {_short(task, _MAX_TASK)}. "
               if task else "")
            + f"Action: {_short(row['what'], _MAX_WHAT)}. "
            f"{'Reject reason' if rejected else 'Result'}: "
            f"{_short(detail, _MAX_RESULT)}. "
            "Now answer directly in chat: report this result for the original task, "
            "do not open the same card again, and do not send raw JSON or "
            "a template"
            + ("; and since the user asked for print in chat, answer "
               "in chat itself, not as a file/card." if rejected
               else "."))
    return guard.mask_secrets(settings, note)[:1500]


def action_entry(row: Any) -> dict:
    """The approval as one action of the resumed turn, so the claim
    guard counts a command the user approved a moment ago. A rejected
    card is NOT an approved action — nothing ran."""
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
            "approved": row["status"] == "executed"}


def inject(db, settings, row: Any,
           reason: str | None = None) -> tuple[str, str] | None:
    """Save the note in the conversation. Returns (conversation_id, note)
    or None when nothing should resume."""
    if not resumable(row):
        return None
    cid = row["conversation_id"]
    if db.query_one("SELECT id FROM conversations WHERE id = ?",
                    (cid,)) is None:
        return None
    note = build_note(settings, row, task=_original_task(db, cid, row),
                      reason=reason)
    agent.save_message(db, cid, "tool", note)
    audit.log_event(db, actor="ora-dot", kind="approval", action="resume",
                    target=str(row["tool"]), detail=f"approval {row['id']}",
                    status="ok")
    return cid, note
