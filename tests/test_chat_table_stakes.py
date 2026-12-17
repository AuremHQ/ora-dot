"""Dot v2 chat table-stakes (lane B): edit + regenerate, copy-ready
message ids, drag-drop attachments (frontend), auto-title, projects,
custom instructions / persona, prompt library, markdown rendering
(frontend), incognito chats, clean export (frontend), onboarding
(frontend).

Backend coverage here: auto-title, edit/regenerate endpoints,
conversations list/get with ids, projects CRUD + move + delete
unassigns (never deletes chats), prompt library CRUD, custom
instructions reaching the model's prompt, temporary chats leaving
nothing stored. Fake adapters only — no Ollama needed.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, profile
from ora_dot.config import Settings
from ora_dot.database import Database


class SilentAdapter:
    """Answers every turn with the same line, no tools."""

    def __init__(self):
        self.seen_prompts: list[list[dict]] = []

    def chat(self, messages, tools=None, model=None):
        self.seen_prompts.append(list(messages))
        return {"role": "assistant", "content": "Fake reply here."}


class EchoAdapter:
    """Answers with the last user message, so edit/regenerate can be
    told apart from the original reply."""

    def chat(self, messages, tools=None, model=None):
        user = [m for m in messages if m.get("role") == "user"]
        last = user[-1]["content"] if user else ""
        return {"role": "assistant", "content": f"Echo: {last}"}


def _client(tmp_path, adapter):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    from ora_dot import skills

    app.state.skills = skills.load_skills()
    app.state.adapter = adapter
    # Entered on purpose (same as test_streaming_context): a bare
    # TestClient opens a fresh portal — a fresh event loop — per
    # request and cancels the background chat-run task when the
    # POST ends, so the run intermittently lands "cancelled" with
    # result None before it finishes. One persistent portal keeps
    # the run alive across polls, like the real server.
    client = TestClient(app)
    client.__enter__()
    return client


def _start_chat(client, message, skill=None):
    r = client.post("/api/chat", json={"message": message, "skill": skill})
    assert r.status_code == 202, r.text
    return r.json()


def _wait_for_done(client, run_id, timeout=60.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"/api/chat/runs/{run_id}")
        assert r.status_code == 200, r.text
        run = r.json()
        if run["status"] in ("done", "error", "cancelled"):
            return run
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} did not finish in {timeout}s")


# --- 1.7 auto-title -------------------------------------------------------

def test_auto_title_short_word_boundary(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    long_first = (
        "Please help me fix the printer on the second floor because "
        "it keeps jamming every single time I try to print anything")
    result = agent.run_chat(db, settings, SilentAdapter(), long_first)
    row = db.query_one(
        "SELECT title FROM conversations WHERE id = ?",
        (result["conversation_id"],))
    title = row["title"]
    # Short, cut at a word boundary, no trailing punctuation.
    assert len(title) <= 48, title
    assert title == "Please help me fix the printer on the second", title
    assert not title.endswith((" ", ".", "!", "?", ",", ";", ":"))


def test_auto_title_short_message_kept_whole(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    result = agent.run_chat(db, settings, SilentAdapter(), "hi there")
    row = db.query_one(
        "SELECT title FROM conversations WHERE id = ?",
        (result["conversation_id"],))
    assert row["title"] == "hi there"


# --- 1.12 / 1.13 edit + regenerate (message ids) --------------------------

def test_conversation_get_has_message_ids(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    run = _wait_for_done(client, _start_chat(client, "hello")["run_id"])
    cid = run["result"]["conversation_id"]
    r = client.get(f"/api/conversations/{cid}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == cid
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert all(isinstance(m["id"], int) for m in body["messages"])
    assert body["messages"][0]["content"] == "hello"


def test_edit_user_message_reruns_from_it(tmp_path):
    client = _client(tmp_path, EchoAdapter())
    run = _wait_for_done(client, _start_chat(client, "first question")["run_id"])
    cid = run["result"]["conversation_id"]
    assert run["result"]["reply"] == "Echo: first question"
    msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
    user_id = msgs[0]["id"]
    r = client.post(
        f"/api/conversations/{cid}/messages/{user_id}/edit",
        json={"content": "edited question"})
    assert r.status_code == 202, r.text
    run2 = _wait_for_done(client, r.json()["run_id"])
    assert run2["status"] == "done", run2
    assert run2["result"]["reply"] == "Echo: edited question"
    # History is the edited turn only — the old reply is gone.
    msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
    assert [m["content"] for m in msgs] == [
        "edited question", "Echo: edited question"]


def test_edit_rejects_assistant_message_and_empty(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    run = _wait_for_done(client, _start_chat(client, "hello")["run_id"])
    cid = run["result"]["conversation_id"]
    msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
    assistant_id = msgs[1]["id"]
    r = client.post(
        f"/api/conversations/{cid}/messages/{assistant_id}/edit",
        json={"content": "nope"})
    assert r.status_code == 400, r.text
    assert "only your own messages" in r.json()["error"]
    r = client.post(
        f"/api/conversations/{cid}/messages/{msgs[0]['id']}/edit",
        json={"content": "   "})
    assert r.status_code == 400, r.text
    r = client.post(
        "/api/conversations/nope/messages/999/edit",
        json={"content": "x"})
    assert r.status_code == 404, r.text


def test_regenerate_reruns_same_text(tmp_path):
    client = _client(tmp_path, EchoAdapter())
    run = _wait_for_done(client, _start_chat(client, "same question")["run_id"])
    cid = run["result"]["conversation_id"]
    r = client.post(f"/api/conversations/{cid}/regenerate")
    assert r.status_code == 202, r.text
    run2 = _wait_for_done(client, r.json()["run_id"])
    assert run2["status"] == "done", run2
    assert run2["result"]["reply"] == "Echo: same question"
    msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
    assert [m["content"] for m in msgs] == [
        "same question", "Echo: same question"]


def test_regenerate_empty_conversation_is_400(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    db = client.app.state.db
    cid = agent.ensure_conversation(db, None, "empty")
    r = client.post(f"/api/conversations/{cid}/regenerate")
    assert r.status_code == 400, r.text


def test_conversations_list_newest_first(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    r1 = _wait_for_done(client, _start_chat(client, "first chat")["run_id"])
    r2 = _wait_for_done(client, _start_chat(client, "second chat")["run_id"])
    body = client.get("/api/conversations").json()
    ids = [c["id"] for c in body["conversations"]]
    assert ids[0] == r2["result"]["conversation_id"]
    assert ids[1] == r1["result"]["conversation_id"]
    assert body["conversations"][0]["message_count"] == 2
    assert body["conversations"][0]["title"] == "second chat"


# --- 1.6 projects ----------------------------------------------------------

def test_projects_crud_and_move(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    r = client.post("/api/projects", json={"name": "  "})
    assert r.status_code == 200 and r.json()["ok"] is False
    r = client.post("/api/projects", json={"name": "Work"})
    assert r.json()["ok"] is True, r.text
    project = r.json()["project"]
    r = client.post("/api/projects", json={"name": "Work"})
    assert r.json()["ok"] is False  # duplicate name
    r = client.put(f"/api/projects/{project['id']}", json={"name": "Home"})
    assert r.json()["ok"] is True
    assert r.json()["project"]["name"] == "Home"
    # Move a conversation into the project, then list by project.
    run = _wait_for_done(client, _start_chat(client, "project chat")["run_id"])
    cid = run["result"]["conversation_id"]
    r = client.put(f"/api/conversations/{cid}/project",
                   json={"project_id": project["id"]})
    assert r.json()["ok"] is True, r.text
    assert r.json()["conversation"]["project_id"] == project["id"]
    body = client.get(
        f"/api/conversations?project_id={project['id']}").json()
    assert [c["id"] for c in body["conversations"]] == [cid]
    body = client.get("/api/conversations").json()
    assert any(c["id"] == cid for c in body["conversations"])
    # Moving to an unknown project fails; moving out works.
    r = client.put(f"/api/conversations/{cid}/project",
                   json={"project_id": 9999})
    assert r.json()["ok"] is False
    r = client.put(f"/api/conversations/{cid}/project",
                   json={"project_id": None})
    assert r.json()["ok"] is True
    assert r.json()["conversation"]["project_id"] is None


def test_delete_project_never_deletes_chats(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    project = client.post("/api/projects", json={"name": "Temp"}).json()["project"]
    run = _wait_for_done(client, _start_chat(client, "keep me")["run_id"])
    cid = run["result"]["conversation_id"]
    client.put(f"/api/conversations/{cid}/project",
               json={"project_id": project["id"]})
    r = client.delete(f"/api/projects/{project['id']}")
    assert r.json()["ok"] is True, r.text
    # The chat is still there, unassigned.
    body = client.get("/api/conversations").json()
    kept = [c for c in body["conversations"] if c["id"] == cid]
    assert len(kept) == 1 and kept[0]["project_id"] is None
    msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
    assert len(msgs) == 2
    assert client.get("/api/projects").json()["projects"] == []


# --- 1.16 prompt library ---------------------------------------------------

def test_prompt_library_crud(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    assert client.get("/api/prompts").json()["prompts"] == []
    r = client.post("/api/prompts",
                    json={"title": "Summarise", "body": "Summarise this: "})
    assert r.json()["ok"] is True, r.text
    prompt = r.json()["prompt"]
    r = client.post("/api/prompts", json={"title": "", "body": "x"})
    assert r.json()["ok"] is False
    r = client.post("/api/prompts", json={"title": "x", "body": ""})
    assert r.json()["ok"] is False
    r = client.put(f"/api/prompts/{prompt['id']}",
                   json={"title": "Summarise it"})
    assert r.json()["ok"] is True
    assert r.json()["prompt"]["title"] == "Summarise it"
    assert r.json()["prompt"]["body"] == "Summarise this:"
    listed = client.get("/api/prompts").json()["prompts"]
    assert [p["id"] for p in listed] == [prompt["id"]]
    r = client.delete(f"/api/prompts/{prompt['id']}")
    assert r.json()["ok"] is True
    assert client.get("/api/prompts").json()["prompts"] == []
    r = client.delete("/api/prompts/9999")
    assert r.json()["ok"] is False


# --- 1.10 custom instructions / persona ------------------------------------

def test_custom_instructions_reach_the_prompt(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    profile.set_preference(db, "custom_instructions",
                           "Always answer in one short sentence.")
    profile.set_preference(db, "persona_name", "Dotty")
    adapter = SilentAdapter()
    result = agent.run_chat(db, settings, adapter, "hi")
    assert result["reply"] == "Fake reply here."
    system = adapter.seen_prompts[0][0]["content"]
    assert "Always answer in one short sentence." in system
    assert "Dotty" in system


def test_custom_instructions_too_long_rejected(tmp_path):
    client = _client(tmp_path, SilentAdapter())
    r = client.put("/api/profile", json={
        "custom_instructions": "x" * 2001})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False
    r = client.put("/api/profile", json={
        "custom_instructions": "Be brief.", "persona_name": "Dotty"})
    assert r.json()["ok"] is True, r.text
    assert r.json()["profile"]["custom_instructions"] == "Be brief."
    assert r.json()["profile"]["persona_name"] == "Dotty"


# --- 1.14 temporary (incognito) chats --------------------------------------

def test_temporary_chat_leaves_nothing_stored(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    before = audit.count_events(db)
    # EchoAdapter, not SilentAdapter: a constant reply would hide a
    # turn that never reached the model (the temp path once sent only
    # the system prompt — the model answered an empty question).
    result = agent.run_chat(db, settings, EchoAdapter(), "secret thing",
                            persist=False)
    assert result["reply"] == "Echo: secret thing"
    assert result["conversation_id"].startswith("tmp-")
    assert db.query("SELECT COUNT(*) AS n FROM conversations")[0]["n"] == 0
    assert db.query("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    assert audit.count_events(db) == before


def test_temporary_chat_endpoint(tmp_path):
    client = _client(tmp_path, EchoAdapter())
    r = client.post("/api/chat",
                    json={"message": "secret thing", "temporary": True})
    assert r.status_code == 202, r.text
    run = _wait_for_done(client, r.json()["run_id"])
    assert run["status"] == "done", run
    # The echo proves the model received the message, not an empty
    # prompt (see test_temporary_chat_leaves_nothing_stored).
    assert run["result"]["reply"] == "Echo: secret thing"
    assert run["result"]["conversation_id"].startswith("tmp-")
    assert client.get("/api/conversations").json()["conversations"] == []
