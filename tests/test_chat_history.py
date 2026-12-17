"""Lane C — chat search + pin/archive/trash + branching + import.

Covers Dot v2 items 1.5 (full-text search over all history), 1.8
(pin / archive / trash), 1.9 (branching) and 1.22 (import ChatGPT /
Claude / Gemini history). Search is verified on a seeded database
with known messages; import is verified with real-format sample
exports (copies live in the lane records dir; the tests below build
the same shapes inline so the suite is self-contained).
"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import chat_history
from ora_dot.config import Settings
from ora_dot.database import Database

ROOT = Path(__file__).resolve().parent.parent


def _setup(tmp_path):
    db = Database(tmp_path / "t.db")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def _seed(db):
    """Three conversations with known messages. `now` is the ISO
    helper from audit so created_at/updated_at stay consistent."""
    from ora_dot import audit

    now = audit.now_iso()
    convs = [
        ("conv-sourdough", "Sourdough starter help", [
            ("user", "My sourdough starter smells like acetone, is it dead?"),
            ("assistant", "It is hungry, not dead. Feed it twice a day."),
            ("user", "How much flour and water per feeding?"),
            ("assistant", "50g flour and 50g water, equal weights."),
        ]),
        ("conv-python", "Python script help", [
            ("user", "Write a python function to reverse a string"),
            ("assistant", "def reverse(s): return s[::-1]"),
        ]),
        ("conv-banff", "Trip plan for Banff", [
            ("user", "Plan a 3 day trip to Banff in December."),
            ("assistant", "Day 1: Lake Louise. Day 2: Banff hot springs."),
        ]),
    ]
    for cid, title, msgs in convs:
        db.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)", (cid, title, now, now))
        for role, content in msgs:
            db.execute(
                "INSERT INTO messages (conversation_id, role, content, "
                "created_at) VALUES (?, ?, ?, ?)",
                (cid, role, content, now))
    return {cid: title for cid, title, _ in convs}


# --- search ---------------------------------------------------------

def test_search_finds_seeded_message_fts(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    result = chat_history.search_conversations(db, "sourdough")
    assert result["ok"] is True
    assert result["engine"] == "fts"
    assert result["matches"], "seeded sourdough message not found"
    assert all(m["conversation_id"] == "conv-sourdough"
               for m in result["matches"])
    assert any("[" in m["snippet"] for m in result["matches"])
    # One row per conversation, even though the title AND all four
    # messages match — and the content hit wins over the title hit.
    assert len(result["matches"]) == 1
    assert result["matches"][0]["field"] == "content"


def test_search_matches_assistant_reply_too(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    result = chat_history.search_conversations(db, "Lake Louise")
    assert result["ok"] is True
    assert [m["conversation_id"] for m in result["matches"]] == ["conv-banff"]
    assert result["matches"][0]["role"] == "assistant"


def test_search_no_results_and_empty_query(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    assert chat_history.search_conversations(db, "zebra")["matches"] == []
    assert chat_history.search_conversations(db, "   ")["ok"] is False
    # FTS operators in the query must not break the search.
    r = chat_history.search_conversations(db, 'sourdough OR "python" *')
    assert r["ok"] is True


def test_search_finds_title_only_match(tmp_path):
    """G24: search covers conversation titles, not just message text.
    'script' and 'help' appear in titles only — no message contains
    them — so a hit must come from the title index."""
    db, _ = _setup(tmp_path)
    _seed(db)
    result = chat_history.search_conversations(db, "script")
    assert result["ok"] is True and result["engine"] == "fts"
    assert [m["conversation_id"] for m in result["matches"]] == ["conv-python"]
    assert result["matches"][0]["field"] == "title"
    assert "[script]" in result["matches"][0]["snippet"].lower()
    both = chat_history.search_conversations(db, "help")
    assert {m["conversation_id"] for m in both["matches"]} == {
        "conv-sourdough", "conv-python"}
    assert all(m["field"] == "title" for m in both["matches"])


def test_rename_reindexes_fts_titles(tmp_path):
    """G24: renaming a chat re-indexes its titles — the new title
    is searchable at once and the old title stops matching."""
    db, _ = _setup(tmp_path)
    _seed(db)
    renamed = chat_history.set_flags(
        db, "conv-python", title="Banana bread notes")
    assert renamed["ok"] is True
    new = chat_history.search_conversations(db, "banana")
    assert [m["conversation_id"] for m in new["matches"]] == ["conv-python"]
    assert new["matches"][0]["field"] == "title"
    assert chat_history.search_conversations(db, "script")["matches"] == []
    # The messages are untouched — content search still finds it.
    content = chat_history.search_conversations(db, "reverse")
    assert [m["conversation_id"] for m in content["matches"]] == ["conv-python"]
    assert content["matches"][0]["field"] == "content"


def test_search_errors_plainly_without_fts_table(tmp_path):
    """G24: no LIKE fallback. If the FTS table is gone, search says
    so plainly instead of silently scanning with LIKE %q%."""
    db, _ = _setup(tmp_path)
    _seed(db)
    conn = sqlite3.connect(str(tmp_path / "t.db"))
    conn.execute("DROP TABLE IF EXISTS messages_fts")
    conn.commit()
    conn.close()
    # A fresh Database handle sees the table is gone.
    db2 = Database(tmp_path / "t.db")
    result = chat_history.search_conversations(db2, "sourdough")
    assert result["ok"] is False
    assert "full-text" in result["error"]
    assert "engine" not in result


def test_search_excludes_trashed_by_default(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    chat_history.trash_conversation(db, "conv-sourdough")
    assert chat_history.search_conversations(db, "sourdough")["matches"] == []
    found = chat_history.search_conversations(
        db, "sourdough", include_trashed=True)
    assert found["matches"], "include_trashed should still find it"


# --- list / pin / archive / trash / restore --------------------------

def test_list_pinned_first_then_newest(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    chat_history.set_flags(db, "conv-banff", pinned=True)
    ids = [c["id"] for c in chat_history.list_conversations(db)]
    assert ids[0] == "conv-banff"
    assert all(c["message_count"] > 0
               for c in chat_history.list_conversations(db))


def test_list_states_filter(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    chat_history.set_flags(db, "conv-python", archived=True)
    chat_history.trash_conversation(db, "conv-banff")
    assert [c["id"] for c in chat_history.list_conversations(db)] == [
        "conv-sourdough"]
    assert [c["id"] for c in chat_history.list_conversations(db, "archived")] == [
        "conv-python"]
    assert [c["id"] for c in chat_history.list_conversations(db, "trash")] == [
        "conv-banff"]
    assert len(chat_history.list_conversations(db, "all")) == 3
    with pytest.raises(ValueError):
        chat_history.list_conversations(db, "nope")


def test_archive_unpins_and_restore_brings_back(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    chat_history.set_flags(db, "conv-python", pinned=True)
    chat_history.set_flags(db, "conv-python", archived=True)
    row = chat_history.get_conversation(db, "conv-python")
    assert row["archived"] is True and row["pinned"] is False
    chat_history.restore_conversation(db, "conv-python")
    row = chat_history.get_conversation(db, "conv-python")
    assert row["archived"] is False and row["trashed"] is False


def test_trash_is_recoverable_and_unknown_chat_errors(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    assert chat_history.trash_conversation(db, "conv-python")["ok"] is True
    # Second trash is refused, not a silent no-op.
    assert chat_history.trash_conversation(db, "conv-python")["ok"] is False
    # Messages survive the trash — restore brings the whole chat back.
    assert chat_history.restore_conversation(db, "conv-python")["ok"] is True
    assert chat_history.get_conversation(db, "conv-python")["message_count"] == 2
    assert chat_history.trash_conversation(db, "missing")["ok"] is False
    assert chat_history.set_flags(db, "missing", pinned=True)["ok"] is False
    assert chat_history.get_conversation(db, "missing") is None


# --- permanent delete (v2 double-confirm, trash first) ---------------

def test_permanent_delete_needs_trash_and_two_confirms(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    # Not trashed yet: refused even with both confirmations.
    r = chat_history.delete_conversation(
        db, "conv-python", confirm=True, confirm_again=True)
    assert r["ok"] is False
    chat_history.trash_conversation(db, "conv-python")
    # Trashed but only one confirmation: refused.
    assert chat_history.delete_conversation(
        db, "conv-python", confirm=True)["ok"] is False
    assert chat_history.delete_conversation(
        db, "conv-python", confirm_again=True)["ok"] is False
    # Still there after the refusals.
    assert chat_history.get_conversation(db, "conv-python") is not None
    # Both confirmations: gone, messages too.
    r = chat_history.delete_conversation(
        db, "conv-python", confirm=True, confirm_again=True)
    assert r["ok"] is True
    assert chat_history.get_conversation(db, "conv-python") is None
    assert db.query(
        "SELECT id FROM messages WHERE conversation_id = ?",
        ("conv-python",)) == []
    assert chat_history.search_conversations(
        db, "reverse a string", include_trashed=True)["matches"] == []


# --- branching --------------------------------------------------------

def test_branch_copies_prefix_and_links_parent(tmp_path):
    db, _ = _setup(tmp_path)
    _seed(db)
    first_two = db.query(
        "SELECT id FROM messages WHERE conversation_id = ? ORDER BY id",
        ("conv-sourdough",))
    anchor = first_two[1]["id"]  # the first assistant reply
    r = chat_history.branch_conversation(db, "conv-sourdough", anchor)
    assert r["ok"] is True
    assert r["message_count"] == 2
    new_id = r["conversation"]["id"]
    assert new_id != "conv-sourdough"
    assert r["conversation"]["parent_id"] == "conv-sourdough"
    assert r["conversation"]["title"] == "Sourdough starter help (branch)"
    assert r["conversation"]["message_count"] == 2
    # The original is untouched, all four messages still there.
    assert chat_history.get_conversation(db, "conv-sourdough")[
        "message_count"] == 4
    # The branch holds exactly the prefix, in order.
    msgs = db.query(
        "SELECT role, content FROM messages WHERE conversation_id = ? "
        "ORDER BY id", (new_id,))
    assert [m["content"] for m in msgs] == [
        "My sourdough starter smells like acetone, is it dead?",
        "It is hungry, not dead. Feed it twice a day.",
    ]
    # Branching from a message in another conversation is refused.
    assert chat_history.branch_conversation(
        db, "conv-python", anchor)["ok"] is False
    assert chat_history.branch_conversation(
        db, "conv-sourdough", 999999)["ok"] is False


# --- import: ChatGPT ---------------------------------------------------

CHATGPT_SAMPLE = [
    {
        "id": "chatgpt-conv-aaa111",
        "title": "Sourdough starter help",
        "create_time": 1763500000.0,
        "update_time": 1763503600.0,
        "current_node": "node-a2",
        "mapping": {
            "root-node": {"id": "root-node", "message": None,
                          "parent": None, "children": ["node-u1"]},
            "node-u1": {"id": "node-u1", "parent": "root-node",
                        "children": ["node-a1"],
                        "message": {"id": "msg-u1",
                                    "author": {"role": "user"},
                                    "create_time": 1763500000.0,
                                    "content": {"content_type": "text",
                                                "parts": [
                                                    ("My sourdough starter "
                                                    "smells like acetone, "
                                                    "is it dead?")]}}},
            "node-a1": {"id": "node-a1", "parent": "node-u1",
                        "children": ["node-u2", "node-u2-abandoned"],
                        "message": {"id": "msg-a1",
                                    "author": {"role": "assistant"},
                                    "create_time": 1763500060.0,
                                    "content": {"content_type": "text",
                                                "parts": [
                                                    ("It is hungry, not "
                                                    "dead. Feed it twice a "
                                                    "day.")]}}},
            "node-u2": {"id": "node-u2", "parent": "node-a1",
                        "children": ["node-a2"],
                        "message": {"id": "msg-u2",
                                    "author": {"role": "user"},
                                    "create_time": 1763501200.0,
                                    "content": {"content_type": "text",
                                                "parts": [
                                                    ("How much flour and "
                                                    "water per feeding?")]}}},
            "node-a2": {"id": "node-a2", "parent": "node-u2",
                        "children": [],
                        "message": {"id": "msg-a2",
                                    "author": {"role": "assistant"},
                                    "create_time": 1763501260.0,
                                    "content": {"content_type": "text",
                                                "parts": [
                                                    ("50g flour and 50g "
                                                    "water.")]}}},
            # Abandoned branch: the user edited the prompt and went
            # another way. This must NOT be imported.
            "node-u2-abandoned": {"id": "node-u2-abandoned",
                                  "parent": "node-a1", "children": [],
                                  "message": {"id": "msg-u2x",
                                              "author": {"role": "user"},
                                              "create_time": 1763501100.0,
                                              "content": {
                                                  "content_type": "text",
                                                  "parts": [
                                                      ("Actually forget it, "
                                                      "I will just buy "
                                                      "bread instead")]}}},
        },
    },
    {
        "id": "chatgpt-conv-bbb222",
        "title": "Python script help",
        "create_time": 1763600000.0,
        "update_time": 1763600600.0,
        "current_node": "n2",
        "mapping": {
            "root-2": {"id": "root-2", "message": None,
                       "parent": None, "children": ["n1"]},
            "n1": {"id": "n1", "parent": "root-2", "children": ["n2"],
                   "message": {"id": "m1", "author": {"role": "user"},
                               "create_time": 1763600000.0,
                               "content": {"content_type": "text",
                                           "parts": [
                                               ("Write a python function "
                                               "to reverse a string")]}}},
            "n2": {"id": "n2", "parent": "n1", "children": [],
                   "message": {"id": "m2", "author": {"role": "assistant"},
                               "create_time": 1763600060.0,
                               "content": {"content_type": "text",
                                           "parts": [
                                               ("def reverse(s):\n    "
                                               "return s[::-1]")]}}},
        },
    },
]


def test_chatgpt_preview_imports_displayed_thread_only(tmp_path):
    db, _ = _setup(tmp_path)
    before = len(chat_history.list_conversations(db, "all"))
    preview = chat_history.preview_parse(
        "conversations.json", json.dumps(CHATGPT_SAMPLE))
    assert preview["ok"] is True
    assert preview["format"] == "chatgpt"
    assert len(preview["conversations"]) == 2
    assert preview["total_messages"] == 6
    first = preview["conversations"][0]
    assert first["title"] == "Sourdough starter help"
    assert first["message_count"] == 4
    # The abandoned branch ("buy bread instead") is NOT in the preview.
    parsed = preview["_parsed"]
    assert not any("buy bread" in m["content"]
                   for c in parsed for m in c["messages"])
    assert any("50g flour" in m["content"]
               for c in parsed for m in c["messages"])
    # Preview writes nothing.
    assert len(chat_history.list_conversations(db, "all")) == before


def test_chatgpt_confirm_imports_selected_only_with_fresh_ids(tmp_path):
    db, _ = _setup(tmp_path)
    preview = chat_history.preview_parse(
        "conversations.json", json.dumps(CHATGPT_SAMPLE))
    result = chat_history.import_parsed(db, preview["_parsed"], selected=[1])
    assert result["ok"] is True
    assert result["imported"] == 1 and result["messages"] == 2
    new_id = result["conversation_ids"][0]
    assert new_id not in ("chatgpt-conv-aaa111", "chatgpt-conv-bbb222")
    row = chat_history.get_conversation(db, new_id)
    assert row["title"] == "Python script help"
    assert row["message_count"] == 2
    # Imported messages are searchable at once (FTS triggers).
    found = chat_history.search_conversations(db, "reverse a string")
    assert any(m["conversation_id"] == new_id for m in found["matches"])


# --- import: Claude -----------------------------------------------------

CLAUDE_SAMPLE = [
    {
        "uuid": "claude-conv-ccc333",
        "name": "Trip plan for Banff",
        "created_at": "2026-11-10T09:00:00.000Z",
        "updated_at": "2026-11-10T09:30:00.000Z",
        "chat_messages": [
            {"uuid": "claude-msg-1", "sender": "human",
             "text": "Plan a 3 day trip to Banff in December.",
             "created_at": "2026-11-10T09:00:00.000Z"},
            {"uuid": "claude-msg-2", "sender": "assistant", "text": "",
             "created_at": "2026-11-10T09:01:00.000Z",
             "content": [
                 {"type": "thinking",
                  "thinking": "The user wants a winter itinerary."},
                 {"type": "text",
                  "text": "Day 1: Lake Louise. Day 2: Banff hot springs."}]},
            {"uuid": "claude-msg-3", "sender": "human",
             "text": "What should I pack for minus 15?",
             "created_at": "2026-11-10T09:20:00.000Z"},
            {"uuid": "claude-msg-4", "sender": "assistant",
             "text": "Layers: thermal base, insulated jacket.",
             "created_at": "2026-11-10T09:21:00.000Z"},
        ],
    },
    # Empty conversation: skipped, never imported.
    {"uuid": "claude-conv-ddd444", "name": "",
     "created_at": "2026-11-11T10:00:00.000Z",
     "updated_at": "2026-11-11T10:00:00.000Z", "chat_messages": []},
]


def test_claude_preview_skips_empty_and_thinking(tmp_path):
    db, _ = _setup(tmp_path)
    preview = chat_history.preview_parse(
        "conversations.json", json.dumps(CLAUDE_SAMPLE))
    assert preview["ok"] is True
    assert preview["format"] == "claude"
    assert len(preview["conversations"]) == 1
    assert preview["conversations"][0]["message_count"] == 4
    parsed = preview["_parsed"][0]
    assert not any("winter itinerary" in m["content"]
                   for m in parsed["messages"])  # thinking skipped
    assert any("Lake Louise" in m["content"]
               for m in parsed["messages"])
    result = chat_history.import_parsed(db, preview["_parsed"])
    assert result["imported"] == 1 and result["messages"] == 4


# --- import: Gemini ------------------------------------------------------

GEMINI_SAMPLE = [
    {"header": "Gemini Apps",
     "title": "Submitted query How do I reverse a string in Python?",
     "time": "2026-11-13T10:00:00.000Z",
     "safeHtmlItem": [{"html": "<p>Use slicing: <code>s[::-1]</code> "
                               "reverses any string.</p>"}]},
    {"header": "Gemini Apps",
     "title": "Submitted query And how do I reverse a list?",
     "time": "2026-11-13T10:12:00.000Z",
     "safeHtmlItem": [{"html": "<p>Call <code>my_list.reverse()</code>.</p>"}]},
    {"header": "Gemini Apps",
     "title": "Submitted query What is the capital of France?",
     "time": "2026-11-14T15:00:00.000Z",
     "safeHtmlItem": [{"html": "<p>The capital of France is Paris.</p>"}]},
    {"header": "Gemini Apps",
     "title": "Created Gemini Canvas titled My packing list",
     "time": "2026-11-14T15:05:00.000Z",
     "subtitles": [{"name": "Passport, jacket, boots, gloves"}]},
]


def test_gemini_preview_groups_sessions_and_strips_html(tmp_path):
    db, _ = _setup(tmp_path)
    preview = chat_history.preview_parse(
        "MyActivity.json", json.dumps(GEMINI_SAMPLE))
    assert preview["ok"] is True
    assert preview["format"] == "gemini"
    # Two sessions: Nov 13 (2 prompts) and Nov 14 (1 prompt + canvas).
    assert len(preview["conversations"]) == 2
    assert preview["total_messages"] == 7
    first = preview["_parsed"][0]
    assert first["title"] == "How do I reverse a string in Python?"
    assert len(first["messages"]) == 4
    # No HTML tags survive the import.
    assert not any("<" in m["content"] or ">" in m["content"]
                   for c in preview["_parsed"] for m in c["messages"])
    assert any("s[::-1]" in m["content"]
               for c in preview["_parsed"] for m in c["messages"])
    second = preview["_parsed"][1]
    assert any(m["content"].startswith("[Canvas]")
               for m in second["messages"])
    result = chat_history.import_parsed(db, preview["_parsed"])
    assert result["imported"] == 2 and result["messages"] == 7


# --- import: validation --------------------------------------------------

def test_preview_rejects_bad_files(tmp_path):
    db, _ = _setup(tmp_path)
    assert chat_history.preview_parse(
        "x.json", "not json at all")["ok"] is False
    assert chat_history.preview_parse(
        "x.json", json.dumps({"hello": "world"}))["ok"] is False
    assert chat_history.preview_parse(
        "x.json", json.dumps([]))["ok"] is False
    assert chat_history.preview_parse(
        "x.json", json.dumps([{"uuid": "e", "name": "empty",
                               "chat_messages": []}]))["ok"] is False
    # Importing nothing selected is refused, not a silent no-op.
    assert chat_history.import_parsed(db, [], selected=[])["ok"] is False


def test_v14_migration_upgrades_a_v13_database(tmp_path):
    """A user database from before this lane (no pin/archive/trash/
    parent columns, no FTS table, version 14 not recorded) gains all
    of it on open — and its existing messages become searchable."""
    from ora_dot import audit

    path = tmp_path / "v13.sqlite3"
    db = Database(path)
    now = audit.now_iso()
    db.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        ("old-conv", "Old chat", now, now))
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) "
        "VALUES (?, ?, ?, ?)",
        ("old-conv", "user", "My sourdough starter smells funny", now))
    assert db.query_one(
        "SELECT version FROM schema_migrations WHERE version = 14") is not None
    # Roll the database back to v13 shape: drop the v14 columns, the
    # FTS table + triggers, and the version-14 record.
    conn = sqlite3.connect(str(path))
    for col in ("pinned", "archived", "trashed", "parent_id"):
        conn.execute(f"ALTER TABLE conversations DROP COLUMN {col}")
    conn.execute("DROP TABLE IF EXISTS messages_fts")
    conn.execute("DROP TRIGGER IF EXISTS messages_fts_insert")
    conn.execute("DROP TRIGGER IF EXISTS messages_fts_delete")
    conn.execute("DROP TRIGGER IF EXISTS messages_fts_update")
    conn.execute("DELETE FROM schema_migrations WHERE version = 14")
    conn.commit()
    conn.close()
    assert db.query_one(
        "SELECT version FROM schema_migrations WHERE version = 14") is None

    Database(path)  # reopen: the v14 migration must run

    conn = sqlite3.connect(str(path))
    cols = {c[1] for c in conn.execute("PRAGMA table_info(conversations)")}
    assert {"pinned", "archived", "trashed", "parent_id"} <= cols
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "messages_fts" in tables
    # G24: the FTS table indexes the title too.
    fts_cols = {c[1] for c in conn.execute(
        "PRAGMA table_info(messages_fts)")}
    assert "title" in fts_cols
    versions = {r[0] for r in conn.execute(
        "SELECT version FROM schema_migrations")}
    assert versions == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn.close()
    # The pre-existing message was backfilled into FTS.
    db2 = Database(path)
    found = chat_history.search_conversations(db2, "sourdough")
    assert found["ok"] is True and found["engine"] == "fts"
    assert any(m["conversation_id"] == "old-conv"
               for m in found["matches"])
    # …and so was its title: 'chat' appears in the title only.
    titled = chat_history.search_conversations(db2, "chat")
    assert any(m["conversation_id"] == "old-conv"
               and m["field"] == "title" for m in titled["matches"])


def test_v14_migration_rebuilds_pre_g24_fts_table(tmp_path):
    """A database whose FTS table is the pre-G24 shape (content only,
    no title column) gets it rebuilt by the migration — that shape
    never shipped, so no real index is lost."""
    db, _ = _setup(tmp_path)
    _seed(db)
    conn = sqlite3.connect(str(tmp_path / "t.db"))
    conn.execute("DROP TABLE IF EXISTS messages_fts")
    for trigger in ("messages_fts_insert", "messages_fts_delete",
                    "messages_fts_update"):
        conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    conn.execute("""
CREATE VIRTUAL TABLE messages_fts USING fts5(
    content, conversation_id UNINDEXED, role UNINDEXED,
    created_at UNINDEXED, tokenize='porter unicode61'
)""")
    conn.execute("""
CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content, conversation_id, role, created_at)
  VALUES (new.id, new.content, new.conversation_id, new.role, new.created_at);
END""")
    conn.execute("""
INSERT INTO messages_fts(rowid, content, conversation_id, role, created_at)
SELECT id, content, conversation_id, role, created_at FROM messages""")
    conn.commit()
    # The migration sees the old shape and rebuilds it with titles.
    Database._migrate_v14(conn)
    conn.commit()
    fts_cols = {c[1] for c in conn.execute(
        "PRAGMA table_info(messages_fts)")}
    assert "title" in fts_cols
    conn.close()
    db2 = Database(tmp_path / "t.db")
    titled = chat_history.search_conversations(db2, "script")
    assert [m["conversation_id"] for m in titled["matches"]] == ["conv-python"]
    assert titled["matches"][0]["field"] == "title"


# --- API -----------------------------------------------------------------

def _authed(tmp_path):
    from tests.test_p0_security import _authed_headers
    return _authed_headers(tmp_path)


def test_api_list_search_trash_branch_import(tmp_path):
    client, auth = _authed(tmp_path)
    db = client.app.state.db
    _seed(db)
    # Unauthenticated list is refused (401). The desktop cookie from
    # an earlier authed response IS a valid token, so clear the jar
    # first — same idiom as test_p0_security's route sweep.
    client.cookies.clear()
    assert client.get(
        "/api/conversations",
        headers={"host": "127.0.0.1:8898"}).status_code == 401
    r = client.get("/api/conversations", headers=auth)
    assert r.status_code == 200
    ids = {c["id"] for c in r.json()["conversations"]}
    assert ids == {"conv-sourdough", "conv-python", "conv-banff"}
    # Search.
    r = client.get("/api/conversations/search", params={"q": "sourdough"},
                   headers=auth)
    assert r.status_code == 200
    assert r.json()["matches"]
    # Pin + trash + restore through the API.
    r = client.patch("/api/conversations/conv-banff",
                     json={"pinned": True}, headers=auth)
    assert r.status_code == 200 and r.json()["conversation"]["pinned"] is True
    r = client.post("/api/conversations/conv-banff/trash", headers=auth)
    assert r.status_code == 200
    r = client.get("/api/conversations", headers=auth)
    assert "conv-banff" not in {c["id"] for c in r.json()["conversations"]}
    r = client.post("/api/conversations/conv-banff/restore", headers=auth)
    assert r.status_code == 200
    # Branch from the first message of the sourdough chat.
    first_msg = db.query_one(
        "SELECT id FROM messages WHERE conversation_id = ? ORDER BY id",
        ("conv-sourdough",))
    r = client.post("/api/conversations/conv-sourdough/branch",
                    json={"message_id": first_msg["id"]}, headers=auth)
    assert r.status_code == 200
    assert r.json()["conversation"]["parent_id"] == "conv-sourdough"
    assert r.json()["message_count"] == 1
    # Import preview + confirm through the API (Claude sample).
    r = client.post("/api/conversations/import/preview",
                    json={"filename": "conversations.json",
                          "content": json.dumps(CLAUDE_SAMPLE)},
                    headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["format"] == "claude"
    assert len(body["conversations"]) == 1
    r = client.post("/api/conversations/import/confirm",
                    json={"filename": "conversations.json",
                          "content": json.dumps(CLAUDE_SAMPLE)},
                    headers=auth)
    assert r.status_code == 200
    assert r.json()["imported"] == 1
    # Permanent delete through the API: trash first, then two confirms.
    client.post("/api/conversations/conv-python/trash", headers=auth)
    r = client.request("DELETE", "/api/conversations/conv-python",
                       json={"confirm": True}, headers=auth)
    assert r.status_code == 200 and r.json()["ok"] is False
    r = client.request("DELETE", "/api/conversations/conv-python",
                       json={"confirm": True, "confirm_again": True},
                       headers=auth)
    assert r.status_code == 200 and r.json()["ok"] is True
    r = client.get("/api/conversations/conv-python", headers=auth)
    assert r.status_code == 404


def test_api_get_conversation_returns_flags(tmp_path):
    client, auth = _authed(tmp_path)
    db = client.app.state.db
    _seed(db)
    r = client.get("/api/conversations/conv-sourdough", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "conv-sourdough"
    assert body["message_count"] == 4
    assert body["pinned"] is False and body["trashed"] is False
    assert len(body["messages"]) == 4
    assert client.get("/api/conversations/nope", headers=auth).status_code == 404
