"""CV-6: graceful cancel of a credential card.

First cancel in a chat: Dot asks whether to go on without the token or
wait. Second cancel for the same service in the same chat: that service
is marked "skip" there, the chat gets a one-line summary, and the
service's tools (and a fresh card for it) are skipped without any call.

Nothing here ever sees a secret: only the service name, a count and a
flag are stored. Saving a token for the service lifts the skip.
"""

from __future__ import annotations

from . import agent, audit, card_store, chat_history

# Tool-name prefix -> service. Kept local on purpose (the CV-2 pause and
# the CV-5 catalog hold their own copies); merge into the catalog later.
_TOOL_PREFIX = {"github_": "github"}

SKIP_AFTER = 2

ASK_LINE = ("No {service} token was given — continue without a token or "
            "wait?")
SKIP_LINE = "{service} token missing — skipping this work"


_CREATE = """
CREATE TABLE IF NOT EXISTS credential_skip (
    conversation_id TEXT NOT NULL,
    service TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (conversation_id, service)
)
"""


def _ensure(db) -> None:
    """Belt over the v26 migration: a database whose recorded
    migrations claim the table exists but does not have it (the
    Dec 16 PC state) must never kill a reply again."""
    db.execute(_CREATE)


def service_for_tool(name: str, args: dict | None) -> str | None:
    if name == "request_credential":
        svc = (args or {}).get("service")
        return svc.strip().lower() if isinstance(svc, str) else None
    for prefix, svc in _TOOL_PREFIX.items():
        if name.startswith(prefix):
            return svc
    return None


def skip_message(service: str) -> str:
    return SKIP_LINE.format(service=service)


def is_skipped(db, conversation_id: str | None, service: str | None) -> bool:
    if not conversation_id or not service:
        return False
    _ensure(db)
    row = db.query_one(
        "SELECT skipped FROM credential_skip "
        "WHERE conversation_id = ? AND service = ?",
        (str(conversation_id), service))
    return bool(row and row["skipped"])


def refusal_for(db, name: str, args: dict | None, gate) -> dict | None:
    """The tool result for a skipped service, or None to run normally."""
    cid = getattr(gate, "conversation_id", None)
    svc = service_for_tool(name, args)
    if svc is None or not is_skipped(db, cid, svc):
        return None
    return {"ok": False, "skipped": True,
            "error": skip_message(svc) + " — the user gave no token, so "
                     "no call will be made to this service."}


def clear(db, service: str) -> None:
    """A token was saved for this service: lift every skip for it."""
    _ensure(db)
    db.execute("DELETE FROM credential_skip WHERE service = ?", (service,))


def _save(db, cid: str, text: str) -> dict:
    agent.save_message(db, cid, "assistant", text)
    row = db.query_one(
        "SELECT id FROM messages WHERE conversation_id = ? "
        "ORDER BY id DESC LIMIT 1", (cid,))
    return {"id": row["id"] if row else None, "role": "assistant",
            "content": text}


def cancel(db, settings, conversation_id: str, service: str,
           card_id: int | None, actor: str = "user") -> dict:
    service = (service or "").strip().lower()
    if not card_store._CRED_SERVICE.match(service):
        return {"ok": False, "error": "bad service", "status": 400}
    if chat_history.get_conversation(db, conversation_id) is None:
        return {"ok": False, "error": "conversation not found",
                "status": 404}
    if card_id is not None:
        row = db.query_one(
            "SELECT state FROM message_cards WHERE id = ? "
            "AND conversation_id = ? AND kind = 'credential'",
            (card_id, conversation_id))
        if row is None:
            return {"ok": False, "error": "card not found", "status": 404}
        if '"saved": true' in (row["state"] or ""):
            return {"ok": False, "error": "token already saved"}
    now = audit.now_iso()
    _ensure(db)
    db.execute(
        "INSERT OR IGNORE INTO credential_skip "
        "(conversation_id, service, count, skipped, updated_at) "
        "VALUES (?, ?, 0, 0, ?)", (conversation_id, service, now))
    before = db.query_one(
        "SELECT count, skipped FROM credential_skip "
        "WHERE conversation_id = ? AND service = ?",
        (conversation_id, service))
    if before["skipped"]:
        return {"ok": True, "cancels": before["count"], "skipped": True,
                "message": None}
    count = before["count"] + 1
    skipped = count >= SKIP_AFTER
    db.execute(
        "UPDATE credential_skip SET count = ?, skipped = ?, updated_at = ? "
        "WHERE conversation_id = ? AND service = ?",
        (count, 1 if skipped else 0, now, conversation_id, service))
    text = (skip_message(service) if skipped
            else ASK_LINE.format(service=service))
    message = _save(db, conversation_id, text)
    if card_id is not None:
        patch = {"cancelled": count}
        if skipped:
            patch["skipped"] = True
        card_store.update_state(db, settings, conversation_id, card_id,
                                patch)
    audit.log_event(db, actor=actor, kind="credential",
                    action="skip" if skipped else "cancel",
                    target=service, detail="", status="ok")
    return {"ok": True, "cancels": count, "skipped": skipped,
            "message": message}
