"""Sidebar v3 Chunk 1: one thread, many bots.

The chat input picks WHO answers (`speaker`). Every message is tagged
with the bot that wrote it. Context is shared (the whole thread goes to
the model), but only the speaking bot's instructions are used. `@name`
at the very START of a message picks the bot for that message. Old
per-bot threads are read-only for the new mode. Without `speaker`
nothing changes (old API contract).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import bot_tags
from ora_dot.config import Settings
from ora_dot.database import Database

try:
    from tests.test_streaming_context import FakeOllama, _client, _wait_for
except ImportError:  # direct file run
    from test_streaming_context import FakeOllama, _client, _wait_for


def _chat(client, **body):
    r = client.post("/api/chat", json=body)
    assert r.status_code in (202, 400, 409), r.text
    if r.status_code != 202:
        return r, None
    return r, _wait_for(client, r.json()["run_id"], "done", timeout=10)


def _env(tmp_path):
    from ora_dot.models import OllamaAdapter
    fake = FakeOllama()
    fake.__enter__()
    adapter = OllamaAdapter(Settings(data_dir=tmp_path, ollama_url=fake.url))
    return fake, _client(tmp_path, adapter)


def _system_prompts(fake):
    out = []
    for p in fake.requests:
        for m in p.get("messages", []):
            if m.get("role") == "system":
                out.append(m.get("content", ""))
    return out


# ---- unit: mention parsing ----------------------------------------------------------

def test_mention_at_start_picks_the_bot(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    assert bot_tags.parse_mention(db, "@coder fix this") == ("coder", "fix this")


def test_mention_matches_name_case_insensitive(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    assert bot_tags.parse_mention(db, "@Researcher find x") == ("researcher", "find x")
    assert bot_tags.parse_mention(db, "@DOT hi") == ("main", "hi")


def test_mention_in_the_middle_is_plain_text(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    assert bot_tags.parse_mention(db, "hello @coder fix") == (None, "hello @coder fix")


def test_leading_space_before_at_is_not_a_mention(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    assert bot_tags.parse_mention(db, " @coder fix")[0] is None


def test_unknown_mention_is_plain_text(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    assert bot_tags.parse_mention(db, "@nobody hi") == (None, "@nobody hi")


def test_mention_needs_a_word_boundary(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    assert bot_tags.parse_mention(db, "@coderx hi")[0] is None
    assert bot_tags.parse_mention(db, "@coder")[0] == "coder"  # bare mention


def test_mention_unicode_and_empty_never_crash(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    for t in ("", "@", "@@coder", "@ coder", "@कोड x", "@" + "a" * 5000):
        bot_tags.parse_mention(db, t)


def test_tags_survive_and_cascade(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    db.execute("INSERT INTO conversations (id, title, bot_id, created_at, updated_at) "
               "VALUES ('c', 't', 'main', 'x', 'x')")
    cur = db.execute("INSERT INTO messages (conversation_id, role, content, created_at) "
                     "VALUES ('c', 'user', 'hi', 'x')")
    mid = cur.lastrowid
    bot_tags.set_tag(db, mid, "c", "coder")
    assert bot_tags.tags_for(db, "c")[mid]["bot_id"] == "coder"
    db.execute("DELETE FROM messages WHERE id = ?", (mid,))
    assert bot_tags.tags_for(db, "c") == {}


def test_a_deleted_bot_tag_falls_back_to_the_id_not_a_crash(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    db.execute("INSERT INTO conversations (id, title, bot_id, created_at, updated_at) "
               "VALUES ('c', 't', 'main', 'x', 'x')")
    cur = db.execute("INSERT INTO messages (conversation_id, role, content, created_at) "
                     "VALUES ('c', 'user', 'hi', 'x')")
    bot_tags.set_tag(db, cur.lastrowid, "c", "gone-bot")
    tag = bot_tags.tags_for(db, "c")[cur.lastrowid]
    assert tag["bot_id"] == "gone-bot" and tag["bot_name"] == "gone-bot"


# ---- integration: one thread, two bots -----------------------------------------------

def test_two_bots_share_one_thread_and_every_message_is_tagged(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r1, f1 = _chat(client, message="hello", speaker="main")
        cid = f1["result"]["conversation_id"]
        _r2, f2 = _chat(client, message="@coder explain it", conversation_id=cid, speaker="main")
        assert f2["result"]["conversation_id"] == cid
        assert f2["result"]["bot_id"] == "coder"
        d = client.get(f"/api/conversations/{cid}").json()
        assert d["bot_id"] == "main"  # the thread stays the main thread
        tags = [(m["role"], m.get("bot_id")) for m in d["messages"]]
        assert tags == [("user", "main"), ("assistant", "main"),
                        ("user", "coder"), ("assistant", "coder")]
        assert d["messages"][2]["bot_name"] == "Coder"
    finally:
        fake.__exit__(None, None, None)


def test_mention_is_stripped_from_the_saved_user_message(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="@coder explain it", speaker="main")
        cid = f["result"]["conversation_id"]
        d = client.get(f"/api/conversations/{cid}").json()
        assert d["messages"][0]["content"] == "explain it"
    finally:
        fake.__exit__(None, None, None)


def test_only_the_speaking_bots_instructions_are_used_but_context_is_shared(tmp_path):
    fake, client = _env(tmp_path)
    try:
        client.patch("/api/bots/coder", json={"instructions": "CODER-ONLY-RULE-X1"})
        client.patch("/api/bots/researcher", json={"instructions": "RESEARCH-ONLY-RULE-Y2"})
        _r, f1 = _chat(client, message="my secret word is PINEAPPLE", speaker="coder")
        cid = f1["result"]["conversation_id"]
        fake.requests.clear()
        _chat(client, message="what was the word?", conversation_id=cid, speaker="researcher")
        prompts = _system_prompts(fake)
        assert prompts and all("RESEARCH-ONLY-RULE-Y2" in p for p in prompts)
        assert all("CODER-ONLY-RULE-X1" not in p for p in prompts)
        sent = " ".join(m.get("content", "") for p in fake.requests
                        for m in p.get("messages", []))
        assert "PINEAPPLE" in sent  # shared context
    finally:
        fake.__exit__(None, None, None)


def test_a_new_thread_in_speaker_mode_belongs_to_main_even_for_another_bot(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="hi", speaker="coder")
        cid = f["result"]["conversation_id"]
        assert client.get(f"/api/conversations/{cid}").json()["bot_id"] == "main"
    finally:
        fake.__exit__(None, None, None)


def test_unknown_speaker_is_400_not_a_silent_main_run(tmp_path):
    fake, client = _env(tmp_path)
    try:
        r, _ = _chat(client, message="hi", speaker="nobody")
        assert r.status_code == 400
    finally:
        fake.__exit__(None, None, None)


def test_old_bot_thread_is_read_only_in_speaker_mode(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="old chat", bot_id="coder")  # old API: creates a coder thread
        old = f["result"]["conversation_id"]
        assert client.get(f"/api/conversations/{old}").json()["read_only"] is True
        r, _ = _chat(client, message="more", conversation_id=old, speaker="coder")
        assert r.status_code == 409
        assert "read-only" in r.json()["error"].lower()
        # nothing was written by the refused request
        d = client.get(f"/api/conversations/{old}").json()
        assert [m["content"] for m in d["messages"] if m["role"] == "user"] == ["old chat"]
    finally:
        fake.__exit__(None, None, None)


def test_main_thread_is_not_read_only(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="hi", speaker="main")
        cid = f["result"]["conversation_id"]
        assert client.get(f"/api/conversations/{cid}").json()["read_only"] is False
    finally:
        fake.__exit__(None, None, None)


def test_old_api_without_speaker_is_unchanged(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="hi", bot_id="coder")
        assert f["result"]["bot_id"] == "coder"
        cid = f["result"]["conversation_id"]
        assert client.get(f"/api/conversations/{cid}").json()["bot_id"] == "coder"
        # an old-API @ is plain text, not a mention
        _r, f2 = _chat(client, message="@researcher hi", conversation_id=cid)
        assert f2["result"]["bot_id"] == "coder"
    finally:
        fake.__exit__(None, None, None)


def test_bare_mention_with_no_text_is_400(tmp_path):
    fake, client = _env(tmp_path)
    try:
        r, _ = _chat(client, message="@coder", speaker="main")
        assert r.status_code == 400
    finally:
        fake.__exit__(None, None, None)


def test_temporary_chat_writes_no_tags(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _chat(client, message="hi", speaker="coder", temporary=True)
        n = client.app.state.db.query_one("SELECT COUNT(*) AS n FROM message_bots")["n"]
        assert n == 0
    finally:
        fake.__exit__(None, None, None)


def test_list_endpoint_can_show_old_bot_threads(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="old coder chat", bot_id="coder")
        old = f["result"]["conversation_id"]
        _r, f2 = _chat(client, message="new main chat", speaker="main")
        new = f2["result"]["conversation_id"]
        ids = {c["id"]: c for c in client.get("/api/conversations?old_bots=1").json()["conversations"]}
        assert old in ids and new not in ids
        assert ids[old]["bot_id"] == "coder"
    finally:
        fake.__exit__(None, None, None)


# ---- security / abuse ---------------------------------------------------------------

def test_sql_and_junk_in_speaker_are_400_not_a_hit(tmp_path):
    fake, client = _env(tmp_path)
    try:
        for bad in ["x' OR '1'='1", "main; DROP TABLE bots;--", "../coder", "A" * 5000, "%00"]:
            r, _ = _chat(client, message="hi", speaker=bad)
            assert r.status_code == 400, bad
        assert client.app.state.db.query_one("SELECT COUNT(*) AS n FROM bots")["n"] == 4
    finally:
        fake.__exit__(None, None, None)


def test_speaker_wrong_type_is_422_not_500(tmp_path):
    fake, client = _env(tmp_path)
    try:
        r = client.post("/api/chat", json={"message": "hi", "speaker": {"$ne": 1}})
        assert r.status_code == 422
    finally:
        fake.__exit__(None, None, None)


def test_a_mention_cannot_reach_a_bot_outside_the_roster(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="@main@coder hi", speaker="main")
        # "@main@coder" is not "@main " — the word contains another @, so plain text
        assert f["result"]["bot_id"] == "main"
    finally:
        fake.__exit__(None, None, None)


def test_email_address_in_the_middle_never_switches_bot(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="mail teji@coder.com please", speaker="main")
        assert f["result"]["bot_id"] == "main"
        cid = f["result"]["conversation_id"]
        d = client.get(f"/api/conversations/{cid}").json()
        assert d["messages"][0]["content"] == "mail teji@coder.com please"
    finally:
        fake.__exit__(None, None, None)


def test_read_only_refusal_also_blocks_a_mention_and_main_speaker(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="old", bot_id="researcher")
        old = f["result"]["conversation_id"]
        for sp, msg in (("main", "hi"), ("coder", "@researcher hi")):
            r, _ = _chat(client, message=msg, conversation_id=old, speaker=sp)
            assert r.status_code == 409
    finally:
        fake.__exit__(None, None, None)


def test_tags_follow_a_deleted_bot_without_breaking_the_page(tmp_path):
    fake, client = _env(tmp_path)
    try:
        _r, f = _chat(client, message="hi", speaker="coder")
        cid = f["result"]["conversation_id"]
        client.request("DELETE", "/api/bots/coder", json={"move_chats_to_main": True, "confirm": True})
        d = client.get(f"/api/conversations/{cid}")
        assert d.status_code == 200
    finally:
        fake.__exit__(None, None, None)
