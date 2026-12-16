"""One thread, many bots (Sidebar v3 Chunk 1).

The chat input picks WHO answers a message. Each message is tagged with
the bot that wrote or answered it (table ``message_bots``). The thread
itself always belongs to the main bot; the whole thread is the shared
context, and only the speaking bot's instructions are used for a turn.

``@name`` works only as the very first characters of a message — never
in the middle, never after a space. Old per-bot threads (a conversation
row whose bot is not main) stay readable but take no new messages from
the new mode.
"""

from __future__ import annotations

import re

from . import bots
from .database import Database

# "@" + word, then end of text or whitespace. No leading space allowed.
_MENTION = re.compile(r"^@([^\s@]{1,64})(?:\s+|$)", re.UNICODE)


def parse_mention(db: Database, text: str) -> tuple[str | None, str]:
    """(bot_id, rest). A leading ``@name`` that matches a bot's id or
    name (case-insensitive) picks that bot and is removed from the text.
    Anything else — middle of the text, unknown name — is plain text."""
    if not isinstance(text, str):
        return None, ""
    m = _MENTION.match(text)
    if m is None:
        return None, text
    word = m.group(1).casefold()
    for b in bots.list_bots(db):
        if word in (str(b["id"]).casefold(), str(b["name"]).casefold()):
            return b["id"], text[m.end():].strip()
    return None, text


def is_read_only(db: Database, conversation_id: str) -> bool:
    """An old per-bot thread: its conversation row belongs to a bot
    other than main."""
    row = db.query_one(
        "SELECT bot_id FROM conversations WHERE id = ?", (conversation_id,))
    if row is None:
        return False
    return (row["bot_id"] or bots.MAIN_BOT_ID) != bots.MAIN_BOT_ID


def max_message_id(db: Database, conversation_id: str) -> int:
    row = db.query_one(
        "SELECT COALESCE(MAX(id), 0) AS m FROM messages "
        "WHERE conversation_id = ?", (conversation_id,))
    return int(row["m"]) if row else 0


def set_tag(db: Database, message_id: int, conversation_id: str,
            bot_id: str) -> None:
    db.execute(
        "INSERT OR REPLACE INTO message_bots "
        "(message_id, conversation_id, bot_id) VALUES (?, ?, ?)",
        (message_id, conversation_id, bot_id))


def tag_turn(db: Database, conversation_id: str, floor_id: int,
             bot_id: str) -> int:
    """Tag the user + assistant messages this turn wrote (ids above the
    floor taken before the run). Returns how many were tagged."""
    rows = db.query(
        "SELECT id FROM messages WHERE conversation_id = ? AND id > ? "
        "AND role IN ('user', 'assistant')", (conversation_id, floor_id))
    for r in rows:
        set_tag(db, r["id"], conversation_id, bot_id)
    return len(rows)


def tags_for(db: Database, conversation_id: str) -> dict[int, dict]:
    """{message_id: {bot_id, bot_name}}. A bot deleted since keeps its
    id as the name — the tag never breaks the page."""
    rows = db.query(
        "SELECT t.message_id AS mid, t.bot_id AS bot_id, b.name AS name "
        "FROM message_bots t LEFT JOIN bots b ON b.id = t.bot_id "
        "WHERE t.conversation_id = ?", (conversation_id,))
    return {r["mid"]: {"bot_id": r["bot_id"],
                       "bot_name": r["name"] or r["bot_id"]} for r in rows}
