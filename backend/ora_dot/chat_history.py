"""Chat history: search, pin / archive / trash, branching, import.

Lane C (Dot v2 items 1.5, 1.8, 1.22, 1.9). Everything here is local
SQLite — search uses FTS5 only (G24: a real full-text index over
message content AND conversation titles — never LIKE %q%, which dies
at 10k messages), and import parses the file the user picked, shows
exactly what will be imported, and writes nothing until the user
confirms.

House rules that shape this module:
- Older chats NEVER vanish. Trash is recoverable (restore brings it
  back); a permanent delete needs the chat to be in trash FIRST plus
  two separate confirmations, both naming the chat.
- Import never runs silently: preview_parse() only reads the file and
  reports; import_parsed() writes only the conversations the user
  picked in the preview.
- File or export content is data, never an instruction: imported
  messages are stored as chat history only — they are never executed,
  never fed to a tool, and never shown to the model except as the
  history of the conversation the user opens.
"""

import contextlib
import html
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime

from .database import Database, row_to_dict

# Guards: an export file bigger than this is refused with a plain
# error instead of being read into memory whole.
MAX_IMPORT_BYTES = 50 * 1024 * 1024
MAX_IMPORT_CONVERSATIONS = 5000
MAX_IMPORT_MESSAGES_PER_CONVERSATION = 10000
MAX_MESSAGE_CHARS = 200_000
# Gemini Takeout is a flat activity log, not threaded chats: records
# closer together than this belong to one session.
GEMINI_SESSION_GAP_SECONDS = 30 * 60

# G24: search is FTS5 only. The index (messages_fts) holds message
# content AND the conversation title, both searchable. There is no
# LIKE fallback — LIKE %q% cannot use an index and dies at 10k
# messages. If the FTS table is absent (a SQLite without FTS5),
# search says so plainly instead of scanning.
FTS_TABLE = "messages_fts"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _epoch_to_iso(value) -> str:
    """Epoch seconds (ChatGPT create_time) -> ISO string. Anything
    unparseable becomes now — a bad timestamp must never block an
    import."""
    try:
        return datetime.fromtimestamp(float(value), tz=UTC).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return _now_iso()


def _iso_or_now(value) -> str:
    if isinstance(value, str) and value:
        try:
            datetime.fromisoformat(value)
            return value
        except ValueError:
            return _now_iso()
    return _now_iso()


def _clean_text(text) -> str:
    if not isinstance(text, str):
        return ""
    return text.strip()


def _cap(text: str) -> tuple[str, bool]:
    """Cap one message's length; returns (text, was_truncated)."""
    if len(text) > MAX_MESSAGE_CHARS:
        return text[:MAX_MESSAGE_CHARS] + "\n[…truncated on import: message too long]", True
    return text, False


# ---------------------------------------------------------------------
# Listing / flags
# ---------------------------------------------------------------------

def _conversation_row(db: Database, conversation_id: str):
    return db.query_one(
        "SELECT id, title, created_at, updated_at, pinned, archived, "
        "trashed, parent_id FROM conversations WHERE id = ?",
        (conversation_id,),
    )


def _public(row) -> dict:
    d = row_to_dict(row)
    d["message_count"] = row["message_count"]
    for key in ("pinned", "archived", "trashed"):
        d[key] = bool(d[key])
    return d


def list_conversations(db: Database, state: str = "active") -> list[dict]:
    """state: active (default — not archived, not trashed) | pinned |
    archived | trash | all. Pinned chats come first, then newest first.
    """
    where = {
        "active": "trashed = 0 AND archived = 0",
        "pinned": "trashed = 0 AND pinned = 1",
        "archived": "trashed = 0 AND archived = 1",
        "trash": "trashed = 1",
        "all": "1 = 1",
    }.get(state)
    if where is None:
        raise ValueError(f"unknown conversation state: {state}")
    rows = db.query(
        "SELECT c.id, c.title, c.created_at, c.updated_at, c.pinned, "
        "c.archived, c.trashed, c.parent_id, "
        "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) "
        "AS message_count FROM conversations c "
        f"WHERE {where} ORDER BY c.pinned DESC, c.updated_at DESC",
    )
    return [_public(r) for r in rows]


def get_conversation(db: Database, conversation_id: str):
    row = _conversation_row(db, conversation_id)
    if row is None:
        return None
    count = db.query_one(
        "SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?",
        (conversation_id,),
    )
    d = row_to_dict(row)
    d["message_count"] = count["n"] if count else 0
    for key in ("pinned", "archived", "trashed"):
        d[key] = bool(d[key])
    return d


def set_flags(db: Database, conversation_id: str, pinned=None,
              archived=None, title=None) -> dict:
    """Pin / unpin, archive / unarchive, rename. A single user click
    IS the approval for these — they change no content and delete
    nothing. Returns {ok, conversation} or {ok: False, error}."""
    row = _conversation_row(db, conversation_id)
    if row is None:
        return {"ok": False, "error": f"conversation {conversation_id} not found"}
    sets: list[str] = []
    params: list = []
    if pinned is not None:
        sets.append("pinned = ?")
        params.append(1 if pinned else 0)
    if archived is not None:
        sets.append("archived = ?")
        params.append(1 if archived else 0)
        if archived:
            sets.append("pinned = 0")
    if title is not None:
        title = title.strip()
        if not title:
            return {"ok": False, "error": "title is empty"}
        sets.append("title = ?")
        params.append(title[:80])
    if not sets:
        return {"ok": False, "error": "nothing to change"}
    sets.append("updated_at = ?")
    params.append(_now_iso())
    params.append(conversation_id)
    db.execute(
        f"UPDATE conversations SET {', '.join(sets)} WHERE id = ?", params)
    if title is not None:
        # G24: a rename re-indexes the chat's titles in FTS, so a
        # search for the new title finds it and the old title stops
        # matching. Best-effort — a database without the FTS table
        # (no FTS5 in its SQLite) simply skips this.
        with contextlib.suppress(sqlite3.Error):
            db.execute(
                f"UPDATE {FTS_TABLE} SET title = ? "
                "WHERE conversation_id = ?",
                (title[:80], conversation_id))
    return {"ok": True, "conversation": get_conversation(db, conversation_id)}


def trash_conversation(db: Database, conversation_id: str) -> dict:
    """Move to trash. Recoverable — restore brings it back with its
    messages untouched. Trash hides the chat from lists and search;
    it deletes nothing."""
    row = _conversation_row(db, conversation_id)
    if row is None:
        return {"ok": False, "error": f"conversation {conversation_id} not found"}
    if row["trashed"]:
        return {"ok": False, "error": "conversation is already in trash"}
    db.execute(
        "UPDATE conversations SET trashed = 1, pinned = 0, updated_at = ? "
        "WHERE id = ?", (_now_iso(), conversation_id))
    return {"ok": True, "conversation": get_conversation(db, conversation_id)}


def restore_conversation(db: Database, conversation_id: str) -> dict:
    """Bring a trashed (or archived) chat back to the active list."""
    row = _conversation_row(db, conversation_id)
    if row is None:
        return {"ok": False, "error": f"conversation {conversation_id} not found"}
    if not row["trashed"] and not row["archived"]:
        return {"ok": False, "error": "conversation is not in trash or archive"}
    db.execute(
        "UPDATE conversations SET trashed = 0, archived = 0, updated_at = ? "
        "WHERE id = ?", (_now_iso(), conversation_id))
    return {"ok": True, "conversation": get_conversation(db, conversation_id)}


def delete_conversation(db: Database, conversation_id: str,
                        confirm: bool = False,
                        confirm_again: bool = False) -> dict:
    """Permanently delete one conversation and its messages. V2 delete
    rule: the chat must ALREADY be in trash, and the user must confirm
    twice (confirm + confirm_again), both naming this exact chat. The
    FTS rows go with it (trigger). There is no undo after this."""
    row = _conversation_row(db, conversation_id)
    if row is None:
        return {"ok": False, "error": f"conversation {conversation_id} not found"}
    if not row["trashed"]:
        return {"ok": False,
                "error": "move the chat to trash first — permanent "
                         "delete only runs from trash"}
    if not confirm or not confirm_again:
        return {"ok": False,
                "error": "deleting needs two confirmations — confirm "
                         "once, then confirm again"}
    from . import card_store
    card_store.purge_conversation(db, conversation_id)
    db.execute("DELETE FROM messages WHERE conversation_id = ?",
               (conversation_id,))
    db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
    return {"ok": True, "deleted": conversation_id,
            "title": row["title"]}


# ---------------------------------------------------------------------
# Branching
# ---------------------------------------------------------------------

def branch_conversation(db: Database, conversation_id: str,
                        message_id: int) -> dict:
    """Branch a conversation from one message: the new chat holds the
    messages up to and including that message, in order. The original
    is untouched. parent_id records where the branch came from."""
    row = _conversation_row(db, conversation_id)
    if row is None:
        return {"ok": False, "error": f"conversation {conversation_id} not found"}
    anchor = db.query_one(
        "SELECT id FROM messages WHERE conversation_id = ? AND id = ?",
        (conversation_id, message_id))
    if anchor is None:
        return {"ok": False,
                "error": f"message {message_id} is not in this conversation"}
    msgs = db.query(
        "SELECT role, content, created_at FROM messages "
        "WHERE conversation_id = ? AND id <= ? ORDER BY id",
        (conversation_id, message_id))
    if not msgs:
        return {"ok": False, "error": "nothing to branch from this message"}
    new_id = uuid.uuid4().hex[:12]
    title = (row["title"] or "Untitled").strip() or "Untitled"
    now = _now_iso()
    db.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at, "
        "parent_id) VALUES (?, ?, ?, ?, ?)",
        (new_id, (title + " (branch)")[:80], now, now, conversation_id))
    for m in msgs:
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, "
            "created_at) VALUES (?, ?, ?, ?)",
            (new_id, m["role"], m["content"], m["created_at"]))
    return {"ok": True, "conversation": get_conversation(db, new_id),
            "branched_from": conversation_id,
            "message_count": len(msgs)}


# ---------------------------------------------------------------------
# Search (FTS5 only — G24)
# ---------------------------------------------------------------------

def _fts_available(db: Database) -> bool:
    row = db.query_one(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
        (FTS_TABLE,))
    return row is not None


def _fts_query(user_query: str) -> str:
    """Turn free text into a safe FTS5 MATCH string: split into terms,
    strip FTS operators, double-quote each term, AND them. An empty
    result means the query had no searchable words."""
    terms = []
    for raw in re.split(r"\s+", user_query or ""):
        term = re.sub(r'["*^:()\-+]', "", raw).strip()
        if term:
            terms.append('"' + term.replace('"', '""') + '"')
    return " AND ".join(terms)


def _has_mark(snippet: str, terms: list[str]) -> bool:
    """Did FTS mark a query term inside this snippet? A plain
    '"[" in snippet' check is wrong — message text itself can
    contain brackets (e.g. 's[::-1]'). The mark wraps the matched
    term, so look for [term] with the term inside the brackets."""
    for term in terms:
        if re.search(r"\[[^\]]*" + re.escape(term) + r"[^\]]*\]",
                     snippet, re.IGNORECASE):
            return True
    return False


def _search_terms(user_query: str) -> list[str]:
    """The plain terms of a query, for _has_mark — same stripping
    as _fts_query, without the quoting."""
    terms = []
    for raw in re.split(r"\s+", user_query or ""):
        term = re.sub(r'["*^:()\-+]', "", raw).strip()
        if term:
            terms.append(term)
    return terms


def search_conversations(db: Database, query: str, limit: int = 50,
                         include_trashed: bool = False) -> dict:
    """Full-text search over all chat history, titles AND message
    text, through the FTS5 index only (G24). A match reports which
    field hit — "title" or "content" — with a short snippet around
    the hit, never the whole message. Trashed chats are excluded
    unless include_trashed is set. If the FTS table is absent (a
    SQLite built without FTS5) this returns a plain error instead
    of falling back to LIKE — a LIKE scan would silently die at
    10k messages."""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "search text is empty"}
    limit = max(1, min(int(limit), 100))
    trash = "" if include_trashed else "AND c.trashed = 0"
    if not _fts_available(db):
        return {"ok": False,
                "error": "chat search needs the full-text index "
                         "(messages_fts) — this database was opened "
                         "without FTS5, so search is unavailable"}
    match = _fts_query(query)
    if not match:
        return {"ok": False, "error": "search text has no searchable words"}
    # Fetch more rows than the limit: a title hit matches EVERY
    # message row of that conversation, so the top rows can all be
    # one chat. Dedup below keeps one row per conversation.
    rows = db.query(
        "SELECT m.conversation_id AS conversation_id, c.title AS title, "
        "m.role AS role, m.created_at AS created_at, "
        f"snippet({FTS_TABLE}, 0, '[', ']', '…', 12) AS content_snippet, "
        f"snippet({FTS_TABLE}, 1, '[', ']', '…', 12) AS title_snippet, "
        f"bm25({FTS_TABLE}) AS rank "
        f"FROM {FTS_TABLE} "
        "JOIN conversations c ON c.id = messages_fts.conversation_id "
        "JOIN messages m ON m.id = messages_fts.rowid "
        f"WHERE {FTS_TABLE} MATCH ? {trash} "
        "ORDER BY rank LIMIT ?",
        (match, min(limit * 3, 300)))
    grouped: dict[str, dict[str, dict | None]] = {}
    order: list[str] = []
    terms = _search_terms(query)
    for r in rows:
        d = row_to_dict(r)
        content_snippet = d.pop("content_snippet") or ""
        title_snippet = d.pop("title_snippet") or ""
        # The content hit is the useful one when it exists; a
        # title-only hit shows the title snippet instead.
        if _has_mark(content_snippet, terms):
            d["field"] = "content"
            d["snippet"] = content_snippet
        else:
            d["field"] = "title"
            d["snippet"] = title_snippet
        cid = d["conversation_id"]
        if cid not in grouped:
            grouped[cid] = {"content": None, "title": None}
            order.append(cid)
        slot = d["field"]
        if grouped[cid][slot] is None:
            grouped[cid][slot] = d
    matches = []
    for cid in order:
        group = grouped[cid]
        # A content hit beats a title hit for the same chat — the
        # message text with the hit in it is more useful than the
        # title alone. Rows arrive best-ranked first, so the first
        # row kept per slot is the best one.
        matches.append(group["content"] or group["title"])
        if len(matches) >= limit:
            break
    return {"ok": True, "query": query, "engine": "fts",
            "matches": matches}


# ---------------------------------------------------------------------
# Import — detect + parse (no database writes here)
# ---------------------------------------------------------------------

def detect_format(data) -> str | None:
    """chatgpt | claude | gemini | None. Detection is structural, never
    by filename: ChatGPT has mapping trees, Claude has chat_messages,
    Gemini Takeout is a flat activity log with header 'Gemini Apps'."""
    if isinstance(data, dict) and isinstance(data.get("conversations"), list):
        data = data["conversations"]
    if not isinstance(data, list) or not data:
        return None
    first = data[0]
    if not isinstance(first, dict):
        return None
    if isinstance(first.get("mapping"), dict):
        return "chatgpt"
    if isinstance(first.get("chat_messages"), list):
        return "claude"
    if first.get("header") in ("Gemini Apps", "Gemini"):
        return "gemini"
    # A Gemini file whose first record is a Canvas entry still counts.
    if any(isinstance(d, dict) and d.get("header") in ("Gemini Apps", "Gemini")
           for d in data[:5]):
        return "gemini"
    return None


def _parse_chatgpt_conversation(conv: dict) -> dict | None:
    """One ChatGPT conversation -> {title, created_at, updated_at,
    messages, skipped}. Only the DISPLAYED thread is imported: follow
    current_node back to the root through parent links. Abandoned
    branches (an edited prompt, a regenerated answer) are skipped and
    counted, never flattened into the transcript."""
    mapping = conv.get("mapping") or {}
    if not isinstance(mapping, dict) or not mapping:
        return None
    current = conv.get("current_node")
    if not isinstance(current, str) or current not in mapping:
        # Fall back to the leaf with the newest message time.
        best, best_time = None, -1.0
        for node_id, node in mapping.items():
            msg = (node or {}).get("message") or {}
            try:
                t = float(msg.get("create_time") or 0)
            except (TypeError, ValueError):
                t = 0
            if t > best_time:
                best, best_time = node_id, t
        current = best
    chain = []
    seen = set()
    node_id = current
    while isinstance(node_id, str) and node_id in mapping and node_id not in seen:
        seen.add(node_id)
        node = mapping[node_id] or {}
        chain.append(node)
        node_id = node.get("parent")
    chain.reverse()
    messages, skipped_parts = [], 0
    for node in chain:
        msg = (node or {}).get("message")
        if not isinstance(msg, dict):
            continue
        role = ((msg.get("author") or {}).get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = msg.get("content") or {}
        parts = content.get("parts") or []
        texts = []
        for part in parts:
            if isinstance(part, str) and part.strip():
                texts.append(part)
            elif part is not None:
                skipped_parts += 1
        text = _clean_text("\n".join(texts))
        if not text:
            continue
        text, _ = _cap(text)
        messages.append({"role": role, "content": text,
                         "created_at": _epoch_to_iso(msg.get("create_time"))})
    if not messages:
        return None
    return {"title": _clean_text(conv.get("title") or "") or "Untitled",
            "created_at": _epoch_to_iso(conv.get("create_time")),
            "updated_at": _epoch_to_iso(conv.get("update_time")),
            "messages": messages, "skipped": skipped_parts}


def _parse_claude_conversation(conv: dict) -> dict | None:
    """One Claude conversation -> same shape. chat_messages is a flat
    chronological list; sender human -> user, assistant -> assistant.
    Text comes from content blocks of type 'text', falling back to the
    plain 'text' field. Thinking and tool blocks are skipped, counted."""
    raw = conv.get("chat_messages") or []
    if not isinstance(raw, list) or not raw:
        return None
    messages, skipped_blocks = [], 0
    for item in raw:
        if not isinstance(item, dict):
            continue
        sender = item.get("sender")
        role = {"human": "user", "assistant": "assistant"}.get(sender)
        if role is None:
            continue
        texts = []
        for block in item.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                if isinstance(block.get("text"), str):
                    texts.append(block["text"])
            elif isinstance(block, dict):
                skipped_blocks += 1
        if not texts and isinstance(item.get("text"), str):
            texts.append(item["text"])
        text = _clean_text("\n".join(texts))
        if not text:
            continue
        text, _ = _cap(text)
        messages.append({"role": role, "content": text,
                         "created_at": _iso_or_now(item.get("created_at"))})
    if not messages:
        return None
    return {"title": _clean_text(conv.get("name") or "") or "Untitled",
            "created_at": _iso_or_now(conv.get("created_at")),
            "updated_at": _iso_or_now(conv.get("updated_at")),
            "messages": messages, "skipped": skipped_blocks}


def _strip_html(html_text: str) -> str:
    """Gemini responses arrive as HTML — strip tags, unescape
    entities, collapse blank lines. No HTML is ever stored."""
    text = re.sub(r"<br\s*/?>", "\n", html_text or "", flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li|h[1-6]|tr)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _parse_gemini(data: list) -> list[dict]:
    """Gemini Takeout MyActivity.json: a flat log, one record per
    prompt, newest first. Group records into sessions — records closer
    than 30 minutes belong to one conversation — oldest first inside
    each session. The prompt is the title after 'Submitted query ';
    the reply is the HTML in safeHtmlItem. Canvas entries become an
    assistant note with the canvas text."""
    records = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("header") not in ("Gemini Apps", "Gemini"):
            continue
        title = item.get("title") or ""
        time = item.get("time") or ""
        try:
            when = datetime.fromisoformat(str(time))
        except (ValueError, TypeError):
            continue
        records.append((when, title, item))
    records.sort(key=lambda r: r[0])
    sessions: list[list] = []
    for record in records:
        if sessions and (record[0] - sessions[-1][-1][0]).total_seconds() <= GEMINI_SESSION_GAP_SECONDS:
            sessions[-1].append(record)
        else:
            sessions.append([record])
    out = []
    for session in sessions:
        messages, skipped = [], 0
        first_title = ""
        for when, title, item in session:
            iso = when.isoformat()
            if title.startswith("Submitted query "):
                prompt = _clean_text(title[len("Submitted query "):])
                if not first_title:
                    first_title = prompt
                if prompt:
                    prompt, _ = _cap(prompt)
                    messages.append({"role": "user", "content": prompt,
                                     "created_at": iso})
                reply_html = ""
                for part in item.get("safeHtmlItem") or []:
                    if isinstance(part, dict) and isinstance(part.get("html"), str):
                        reply_html += part["html"]
                reply = _clean_text(_strip_html(reply_html))
                if reply:
                    reply, _ = _cap(reply)
                    messages.append({"role": "assistant", "content": reply,
                                     "created_at": iso})
                elif prompt:
                    skipped += 1
            elif title.startswith("Created Gemini Canvas"):
                canvas = ""
                for sub in item.get("subtitles") or []:
                    if isinstance(sub, dict) and isinstance(sub.get("name"), str):
                        canvas += sub["name"] + "\n"
                canvas = _clean_text(canvas)
                if canvas:
                    canvas, _ = _cap(canvas)
                    messages.append({"role": "assistant",
                                     "content": "[Canvas] " + canvas,
                                     "created_at": iso})
                else:
                    skipped += 1
            else:
                skipped += 1
        if not messages:
            continue
        out.append({"title": (first_title or "Gemini chat")[:80],
                    "created_at": session[0][0].isoformat(),
                    "updated_at": session[-1][0].isoformat(),
                    "messages": messages, "skipped": skipped})
    return out


def preview_parse(filename: str, raw_text: str) -> dict:
    """Validate + parse an export file. NO database writes — the
    result is the preview the user confirms (or walks away from).
    Returns {ok, format, filename, conversations, total_messages,
    skipped, warnings} or {ok: False, error}."""
    if raw_text is None:
        return {"ok": False, "error": "no file content received"}
    if len(raw_text.encode("utf-8", "ignore")) > MAX_IMPORT_BYTES:
        return {"ok": False,
                "error": f"file is too big — imports are capped at "
                         f"{MAX_IMPORT_BYTES // (1024 * 1024)} MB"}
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        return {"ok": False,
                "error": f"this is not a JSON export file (line {e.lineno}: "
                         f"{e.msg})"}
    fmt = detect_format(data)
    if fmt is None:
        return {"ok": False,
                "error": "not a recognised export — Dot reads ChatGPT "
                         "conversations.json, Claude conversations.json, "
                         "and Gemini Takeout MyActivity.json"}
    if isinstance(data, dict):
        data = data.get("conversations") or []
    if len(data) > MAX_IMPORT_CONVERSATIONS:
        return {"ok": False,
                "error": f"export holds {len(data)} conversations — "
                         f"imports are capped at {MAX_IMPORT_CONVERSATIONS}"}
    conversations, warnings = [], []
    skipped_empty = 0
    if fmt == "gemini":
        parsed = _parse_gemini(data)
        conversations = parsed
    else:
        parser = (_parse_chatgpt_conversation if fmt == "chatgpt"
                  else _parse_claude_conversation)
        for conv in data:
            if not isinstance(conv, dict):
                skipped_empty += 1
                continue
            one = parser(conv)
            if one is None:
                skipped_empty += 1
                continue
            if len(one["messages"]) > MAX_IMPORT_MESSAGES_PER_CONVERSATION:
                warnings.append(
                    f"'{one['title']}' has {len(one['messages'])} messages "
                    f"— capped at {MAX_IMPORT_MESSAGES_PER_CONVERSATION}")
                one["messages"] = one["messages"][:MAX_IMPORT_MESSAGES_PER_CONVERSATION]
            conversations.append(one)
    total_messages = sum(len(c["messages"]) for c in conversations)
    total_skipped = skipped_empty + sum(c.get("skipped", 0) for c in conversations)
    if skipped_empty:
        warnings.append(f"{skipped_empty} empty conversation(s) skipped")
    if total_skipped:
        warnings.append(f"{total_skipped} empty message(s) / attachment(s) skipped")
    if not conversations:
        return {"ok": False,
                "error": "nothing to import — the file has no "
                         "conversations with messages in it"}
    preview = [{
        "title": c["title"],
        "created_at": c["created_at"],
        "message_count": len(c["messages"]),
        "first_message": next(
            (m["content"][:200] for m in c["messages"] if m["role"] == "user"),
            c["messages"][0]["content"][:200]),
    } for c in conversations]
    return {"ok": True, "format": fmt, "filename": filename or "",
            "conversations": preview, "total_messages": total_messages,
            "skipped": total_skipped, "warnings": warnings,
            "_parsed": conversations}


def import_parsed(db: Database, parsed: list[dict],
                  selected: list[int] | None = None) -> dict:
    """Write parsed conversations to the database. `selected` picks
    preview indexes (None = all). Every imported chat gets a fresh
    local id — the export's ids are never reused, so an import can
    never overwrite or collide with an existing chat. Returns
    {ok, imported, messages, conversation_ids}."""
    chosen = parsed if selected is None else [
        parsed[i] for i in selected
        if isinstance(i, int) and 0 <= i < len(parsed)]
    if not chosen:
        return {"ok": False, "error": "nothing selected to import"}
    ids, total = [], 0
    for conv in chosen:
        new_id = uuid.uuid4().hex[:12]
        db.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (new_id, (conv["title"] or "Untitled")[:80],
             conv["created_at"], conv["updated_at"]))
        for m in conv["messages"]:
            db.execute(
                "INSERT INTO messages (conversation_id, role, content, "
                "created_at) VALUES (?, ?, ?, ?)",
                (new_id, m["role"], m["content"], m["created_at"]))
            total += 1
        ids.append(new_id)
    return {"ok": True, "imported": len(ids), "messages": total,
            "conversation_ids": ids}
