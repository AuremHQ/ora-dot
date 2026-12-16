"""Proactive messages (Sidebar v3, chunk 7).

When work finishes, Dot speaks first in the chat: one assistant
message with a proactive card, in the same thread the work belongs
to (or the latest chat), saved so a reload shows it again. The
notification row stays the delivery of record; this is the chat
copy. Approvals never post here — their card is already on screen.
A "working" toast never posts; only finished work does. Quiet
hours hold the message until they end (release_held), and the
off-switch is honoured by notify() before we are called.
"""

from __future__ import annotations

from . import audit, card_store, guard
from .database import Database


def _thread(db: Database, thread_id: str | None) -> str | None:
    if thread_id:
        row = db.query_one("SELECT id FROM conversations WHERE id = ?",
                           (thread_id,))
        if row is not None:
            return thread_id
    row = db.query_one(
        "SELECT id FROM conversations ORDER BY updated_at DESC LIMIT 1")
    return row["id"] if row is not None else None


def post(db: Database, note: dict) -> dict:
    """Post one proactive chat message for a notification row.
    Idempotent per notification id: a second call posts nothing."""
    if note.get("kind") == "approval" or note.get("job_state") == "working":
        return {"ok": False, "skipped": True}
    nid = note.get("id")
    if not isinstance(nid, int):
        return {"ok": False, "error": "no notification id"}
    seen = db.query_one(
        "SELECT id FROM message_cards WHERE kind = 'proactive' "
        "AND state LIKE ?", (f'%"notification_id": {nid}%',))
    if seen is not None:
        return {"ok": True, "duplicate": True}
    cid = _thread(db, note.get("thread_id") or None)
    if cid is None:
        return {"ok": False, "error": "no conversation yet"}
    title = guard.mask_secrets(None, str(note.get("title") or ""))[:300]
    body = guard.mask_secrets(None, str(note.get("body") or ""))[:500]
    line = title if not body else f"{title}\n{body}"
    now = audit.now_iso()
    cur = db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) "
        "VALUES (?, 'assistant', ?, ?)", (cid, line, now))
    db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?",
               (now, cid))
    saved = card_store.save_card(
        db, None, cid, cur.lastrowid, "proactive",
        {"notification_id": nid, "kind": str(note.get("kind") or "info"),
         "title": title, "body": body})
    if not saved.get("ok"):
        return saved
    return {"ok": True, "conversation_id": cid,
            "message_id": cur.lastrowid, "card_id": saved["id"]}


def release_held(db: Database) -> int:
    """Post held proactive messages once quiet hours are over.
    Returns how many were posted. Held rows become in-app rows."""
    from . import notifications

    if notifications.quiet_hours_active(db):
        return 0
    rows = db.query(
        "SELECT * FROM notifications WHERE delivered_via = 'held' "
        "AND read = 0 ORDER BY id")
    posted = 0
    for row in rows:
        note = notifications._public(dict(row))
        if post(db, note).get("ok"):
            posted += 1
        db.execute(
            "UPDATE notifications SET delivered_via = 'in-app', "
            "suppressed_quiet_hours = 0 WHERE id = ?", (note["id"],))
    return posted
