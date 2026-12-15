"""Bot roster (Phase 1): named bots in the sidebar, each with its own
persona + skill subset + model + thread. The main bot stays qwen3:8b
by default; a bot's model is empty when it means "the default".

Every test runs against the real HTTP API (TestClient) and the real
agent loop unless it says otherwise — same harness as
test_model_selection.py (FakeOllama HTTP server / StreamAdapter).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import agent, bots
from ora_dot.config import Settings
from ora_dot.database import Database

try:  # tests/ is a package (has __init__.py) under pytest
    from tests.test_streaming_context import (
        FakeOllama,
        StreamAdapter,
        _client,
        _wait_for,
    )
except ImportError:  # direct file run
    from test_streaming_context import FakeOllama, StreamAdapter, _client, _wait_for

EMBEDDING = {"name": "nomic-embed-text:latest", "size": 274000000}


# --- roster storage -------------------------------------------------------

def test_migration_seeds_four_bots(tmp_path):
    """A fresh database has the starter roster: Dot (main, all
    skills, default model) plus Coder, Researcher, Support — each
    with its own skill subset."""
    db = Database(tmp_path / "test.sqlite3")
    roster = bots.list_bots(db)
    by_id = {b["id"]: b for b in roster}
    assert [b["id"] for b in roster] == [
        "main", "coder", "researcher", "support"]
    assert by_id["main"]["name"] == "Dot"
    assert by_id["main"]["skills"] == []  # empty = all skills
    assert by_id["main"]["model"] == ""  # empty = default model
    assert by_id["coder"]["skills"] == [
        "code-explain", "code-write", "code-fix", "code-review",
        "test-author", "astryx-ui", "general-assistant"]
    assert "research-public-web" in by_id["researcher"]["skills"]
    assert "email-assistant" in by_id["support"]["skills"]
    for b in roster:
        assert b["job"], b["id"]
        assert b["instructions"] is not None


def test_new_conversation_belongs_to_main_by_default(tmp_path):
    """A conversation created with no bot is the main bot's thread."""
    db = Database(tmp_path / "test.sqlite3")
    cid = agent.ensure_conversation(db, None, "hello there")
    row = db.query_one(
        "SELECT bot_id FROM conversations WHERE id = ?", (cid,))
    assert row["bot_id"] == "main"


def test_create_bot_validation(tmp_path):
    """Empty / over-long names, over-long instructions and unknown
    skills are all refused — never stored."""
    db = Database(tmp_path / "test.sqlite3")
    skill_names = {"general-assistant", "code-write"}
    assert bots.create_bot(db, "", skill_names=skill_names)["ok"] is False
    assert bots.create_bot(db, "x" * 41,
                           skill_names=skill_names)["ok"] is False
    assert bots.create_bot(
        db, "Tester", instructions="x" * 4001,
        skill_names=skill_names)["ok"] is False
    assert bots.create_bot(
        db, "Tester", skills=["no-such-skill"],
        skill_names=skill_names)["ok"] is False
    assert bots.create_bot(
        db, "Tester", skills=["code-write"],
        skill_names=skill_names)["ok"] is True
    assert len(bots.list_bots(db)) == 5


def test_long_instructions_up_to_4000_accepted(tmp_path):
    """Long bot instructions fit: 4000 chars accepted, 4001 refused
    (limit doubled from 2000, 2026-12-15)."""
    db = Database(tmp_path / "test.sqlite3")
    skill_names = {"general-assistant"}
    assert bots.MAX_INSTRUCTIONS == 4000
    created = bots.create_bot(
        db, "Longy", instructions="x" * 4000,
        skill_names=skill_names)
    assert created["ok"] is True
    assert len(created["bot"]["instructions"]) == 4000
    assert bots.create_bot(
        db, "Toolong", instructions="x" * 4001,
        skill_names=skill_names)["ok"] is False


def test_create_update_delete_bot_moves_chats_to_main(tmp_path):
    """Create → rename → delete. Deleting a bot never deletes its
    chats: they move to the main bot, like deleting a project."""
    db = Database(tmp_path / "test.sqlite3")
    created = bots.create_bot(db, "Tester", job="Tests things",
                              skills=["general-assistant"],
                              skill_names={"general-assistant"})
    assert created["ok"] is True
    bot_id = created["bot"]["id"]
    cid = agent.ensure_conversation(db, None, "hello", bot_id=bot_id)
    updated = bots.update_bot(db, bot_id, job="Tests things twice")
    assert updated["ok"] is True
    assert updated["bot"]["job"] == "Tests things twice"
    assert bots.update_bot(db, "no-such-bot", job="x")["ok"] is False
    deleted = bots.delete_bot(db, bot_id)
    assert deleted["ok"] is True
    assert bots.get_bot(db, bot_id) is None
    row = db.query_one(
        "SELECT bot_id FROM conversations WHERE id = ?", (cid,))
    assert row["bot_id"] == "main"


def test_delete_main_bot_refused(tmp_path):
    """The main bot is the fallback every chat has — it cannot be
    deleted."""
    db = Database(tmp_path / "test.sqlite3")
    assert bots.delete_bot(db, "main")["ok"] is False
    assert bots.get_bot(db, "main") is not None


def test_effective_model(tmp_path):
    """A bot with no model runs the default; a bot with a model runs
    that model; no bot at all is the main bot's behaviour."""
    assert bots.effective_model(None, "qwen3:8b") == "qwen3:8b"
    assert bots.effective_model({"model": ""}, "qwen3:8b") == "qwen3:8b"
    assert bots.effective_model({"model": "qwen3:4b"},
                                "qwen3:8b") == "qwen3:4b"


def test_resolve_chat_model_requested_override():
    """_resolve_chat_model takes a requested model (the bot's): an
    installed one is used, a missing one falls back to qwen3:8b for
    that turn only — the same rule as the global model."""

    class StubAdapter:
        model = "qwen3:8b"

        def list_models(self):
            return [{"name": "qwen3:8b"}, {"name": "qwen3:4b"}]

    settings = Settings(data_dir=Path("/tmp"))
    effective, fallback, requested = agent._resolve_chat_model(
        StubAdapter(), settings, requested="qwen3:4b")
    assert (effective, fallback, requested) == (
        "qwen3:4b", None, "qwen3:4b")
    effective, fallback, requested = agent._resolve_chat_model(
        StubAdapter(), settings, requested="gone-model:latest")
    assert effective == "qwen3:8b"
    assert fallback == {"requested": "gone-model:latest",
                        "used": "qwen3:8b"}


# --- roster API -----------------------------------------------------------

def test_list_bots_endpoint(tmp_path):
    """GET /api/bots lists the starter roster, main first."""
    with FakeOllama() as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        r = client.get("/api/bots")
        assert r.status_code == 200
        ids = [b["id"] for b in r.json()["bots"]]
        assert ids == ["main", "coder", "researcher", "support"]


def test_create_bot_endpoint_validation(tmp_path):
    """POST /api/bots refuses an empty name, an unknown skill, a
    model Ollama does not have, and an embedding-only model."""
    with FakeOllama(
            extra_models=[EMBEDDING],
            show_caps={"nomic-embed-text:latest": ["embedding"]}) as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        r = client.post("/api/bots", json={"name": ""})
        assert r.status_code == 400
        r = client.post("/api/bots", json={
            "name": "Tester", "skills": ["no-such-skill"]})
        assert r.status_code == 400
        assert "unknown skill" in r.json()["error"]
        r = client.post("/api/bots", json={
            "name": "Tester", "model": "gone-model:latest"})
        assert r.status_code == 400
        assert "not installed" in r.json()["error"]
        r = client.post("/api/bots", json={
            "name": "Tester", "model": "nomic-embed-text:latest"})
        assert r.status_code == 400
        assert "embedding" in r.json()["error"].lower()
        r = client.post("/api/bots", json={
            "name": "Tester", "job": "Tests things",
            "skills": ["general-assistant"]})
        assert r.status_code == 200
        assert r.json()["bot"]["name"] == "Tester"
        assert len(client.get("/api/bots").json()["bots"]) == 5


def test_update_bot_model_refuses_embedding(tmp_path):
    """PATCHing a bot to an embedding-only model is refused the same
    way the global model picker refuses it."""
    with FakeOllama(
            extra_models=[EMBEDDING],
            show_caps={"nomic-embed-text:latest": ["embedding"]}) as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        r = client.patch("/api/bots/coder",
                         json={"model": "nomic-embed-text:latest"})
        assert r.status_code == 400
        r = client.patch("/api/bots/no-such-bot", json={"model": "qwen3:4b"})
        assert r.status_code == 404


def test_chat_under_bot_uses_bot_model(tmp_path):
    """After picking qwen3:4b for Coder, a chat with Coder really
    runs on qwen3:4b — the request Ollama receives carries that
    model — and the result names the bot."""
    with FakeOllama() as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        r = client.patch("/api/bots/coder", json={"model": "qwen3:4b"})
        assert r.status_code == 200
        run = client.post("/api/chat", json={
            "message": "hi", "bot_id": "coder"}).json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        assert final["result"]["status"] == "ok"
        assert final["result"]["bot_id"] == "coder"
        assert final["result"]["bot_name"] == "Coder"
        chat_reqs = [p for p in fake.requests if "messages" in p]
        assert chat_reqs, "no chat request reached Ollama"
        assert all(p["model"] == "qwen3:4b" for p in chat_reqs)
        # The main bot is untouched: its next turn still runs the
        # default model, and the global setting never moved.
        assert client.app.state.settings.model == "qwen3:8b"
        assert adapter.model == "qwen3:8b"


def test_chat_without_bot_is_main(tmp_path):
    """No bot_id means the main bot: the result and the stored
    conversation both say so."""
    with FakeOllama() as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        run = client.post("/api/chat", json={"message": "hi"}).json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        assert final["result"]["status"] == "ok"
        assert final["result"]["bot_id"] == "main"
        cid = final["result"]["conversation_id"]
        row = client.app.state.db.query_one(
            "SELECT bot_id FROM conversations WHERE id = ?", (cid,))
        assert row["bot_id"] == "main"


def test_unknown_bot_chat_400(tmp_path):
    """A chat for a bot that does not exist is a 400, never a silent
    run as the main bot."""
    with FakeOllama() as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        r = client.post("/api/chat", json={
            "message": "hi", "bot_id": "no-such-bot"})
        assert r.status_code == 400
        assert "no-such-bot" in r.json()["error"]


def test_bot_persona_and_skill_subset(tmp_path):
    """A turn under Coder carries Coder's instructions in the system
    prompt, and the skill router can only pick inside Coder's
    subset: a "look up" request that would route to
    research-public-web under the main bot stays general-assistant
    here, and the research skill is never listed."""
    adapter = StreamAdapter(chunks=("Hello.",))
    client = _client(tmp_path, adapter)
    run = client.post("/api/chat", json={
        "message": "look up the weather in Brampton",
        "bot_id": "coder"}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    result = final["result"]
    assert result["status"] == "ok"
    assert result["skill"] == "general-assistant"
    assert result["bot_id"] == "coder"
    assert adapter.seen_messages, "adapter saw no prompt"
    system = adapter.seen_messages[0]["content"]
    assert "You are Coder" in system
    assert "coding bot" in system
    assert "research-public-web" not in system


def test_conversations_list_filters_by_bot(tmp_path):
    """GET /api/conversations?bot_id=coder lists only Coder's
    threads; the main bot's chats are not in it."""
    with FakeOllama() as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        run = client.post("/api/chat", json={
            "message": "hi", "bot_id": "coder"}).json()
        _wait_for(client, run["run_id"], "done", timeout=10)
        run = client.post("/api/chat", json={"message": "hi"}).json()
        _wait_for(client, run["run_id"], "done", timeout=10)
        coder_rows = client.get(
            "/api/conversations?bot_id=coder").json()["conversations"]
        assert len(coder_rows) == 1
        assert coder_rows[0]["bot_id"] == "coder"
        main_rows = client.get(
            "/api/conversations?bot_id=main").json()["conversations"]
        assert len(main_rows) == 1
        assert main_rows[0]["bot_id"] == "main"
        all_rows = client.get("/api/conversations").json()["conversations"]
        assert len(all_rows) == 2


def test_delete_bot_moves_chats_to_main(tmp_path):
    """Deleting Coder moves its thread to the main bot — the chat
    itself survives — and the roster no longer lists Coder."""
    with FakeOllama() as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        run = client.post("/api/chat", json={
            "message": "hi", "bot_id": "coder"}).json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        cid = final["result"]["conversation_id"]
        # Delete needs two confirmations, like every delete in Dot.
        r = client.request("DELETE", "/api/bots/coder",
                           json={"confirm": True})
        assert r.status_code == 400
        r = client.request("DELETE", "/api/bots/coder", json={
            "confirm": True, "confirm_again": True})
        assert r.status_code == 200
        assert r.json()["ok"] is True
        row = client.app.state.db.query_one(
            "SELECT bot_id FROM conversations WHERE id = ?", (cid,))
        assert row["bot_id"] == "main"
        ids = [b["id"] for b in client.get("/api/bots").json()["bots"]]
        assert "coder" not in ids
        # The main bot cannot be deleted, even with both confirms.
        r = client.request("DELETE", "/api/bots/main", json={
            "confirm": True, "confirm_again": True})
        assert r.status_code == 400


def test_regenerate_keeps_bot(tmp_path):
    """Regenerating a reply in Coder's thread re-runs it as Coder —
    same bot, same model — not as the main bot."""
    with FakeOllama() as fake:
        from ora_dot.models import OllamaAdapter
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        client.patch("/api/bots/coder", json={"model": "qwen3:4b"})
        run = client.post("/api/chat", json={
            "message": "hi", "bot_id": "coder"}).json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        cid = final["result"]["conversation_id"]
        run = client.post(
            f"/api/conversations/{cid}/regenerate").json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        assert final["result"]["status"] == "ok"
        assert final["result"]["bot_id"] == "coder"
        chat_reqs = [p for p in fake.requests if "messages" in p]
        assert all(p["model"] == "qwen3:4b" for p in chat_reqs)
