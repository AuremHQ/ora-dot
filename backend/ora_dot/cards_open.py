"""Open a Memory / Documents / Drop Inbox card in the chat (chunk 3).

Ctrl+K "Open Memory" and friends call this. It adds one short assistant
message to the chat (a new chat if none is open) and saves the card on
it, so a reload shows the card again (chunk 0). The card holds view
state only; its data is read live from the app.
"""

from . import agent, audit, card_store
from .config import Settings
from .database import Database

_LINES = {
    "memory": ("Memory", "Here is your memory. Approve what Dot proposed, or forget what you no longer want."),
    "documents": ("Documents", "Your documents. Search, add a file (text or PDF, up to 10 MB), or open one."),
    "credential": ("Add a token or key", "Add a token, personal access token (PAT) or API key. It is saved in your vault on this PC. Dot never sees it."),
    "notes": ("Notes", "Your notes. Search, read one, or add a new note."),
    "vault": ("Secrets", "The names of what is saved in your vault. Values are never shown here. Add a token from the card below."),
    "triggers": ("Triggers", "Your scheduled tasks and triggers. Pause one, or turn it back on."),
    "plugins": ("Plugins", "Your plugins. Turn one on or off. A new plugin is scanned by SkillSpector first, and a blocked one is never installed."),
    "media": ("Media", "Files Media Studio made on this PC. Use one in this chat when you are ready."),
    "inbox": ("Drop Inbox", "Files that arrived in your Drop Inbox. Draft from one when you are ready."),
}


def open_card(db: Database, settings: Settings, kind: str,
              conversation_id: str | None) -> dict:
    if kind not in card_store.OPENABLE:
        return {"ok": False, "error": "unknown card"}
    if conversation_id is not None:
        row = db.query_one("SELECT id FROM conversations WHERE id = ?",
                           (conversation_id,))
        if row is None:
            return {"ok": False, "error": "conversation not found"}
    title, line = _LINES[kind]
    cid = agent.ensure_conversation(db, conversation_id, title)
    now = audit.now_iso()
    cur = db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) "
        "VALUES (?, 'assistant', ?, ?)", (cid, line, now))
    mid = cur.lastrowid
    db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?",
               (now, cid))
    saved = card_store.save_card(db, settings, cid, mid, kind, {})
    if not saved.get("ok"):
        return saved
    return {"ok": True, "conversation_id": cid,
            "message": {"id": mid, "role": "assistant", "content": line,
                        "cards": [{"id": saved["id"], "kind": kind, "v": 1,
                                   "state": {}, "stale": False}]}}
