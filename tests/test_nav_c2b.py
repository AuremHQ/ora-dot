"""Sidebar v3 chunk 2b (backend half).

1. GET /api/browser-agent/active: the number behind the nav "Browser"
   badge. Same auth as every other /api route (desktop token), no new
   scheme. A run counts while it is not in a terminal state, so
   `awaiting_approval` counts: it still needs the user.
2. Regenerate / edit use the bot that wrote THAT message (one thread,
   many bots), not the thread's bot.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import bot_tags, browser_agent
from ora_dot.config import Settings
from ora_dot.database import Database

try:
    from tests.test_streaming_context import FakeOllama, _client, _wait_for
except ImportError:  # direct file run
    from test_streaming_context import FakeOllama, _client, _wait_for

LOCAL = {"host": "127.0.0.1:8898"}


def _env(tmp_path):
    from ora_dot.models import OllamaAdapter
    fake = FakeOllama()
    fake.__enter__()
    adapter = OllamaAdapter(Settings(data_dir=tmp_path, ollama_url=fake.url))
    return fake, _client(tmp_path, adapter)


def _chat(client, **body):
    r = client.post("/api/chat", json=body)
    assert r.status_code == 202, r.text
    return _wait_for(client, r.json()["run_id"], "done", timeout=10)


def _system_prompts(fake):
    return [m.get("content", "") for p in fake.requests
            for m in p.get("messages", []) if m.get("role") == "system"]


# ---- active runs ------------------------------------------------------------

def _runs_db(tmp_path):
    return Database(tmp_path / "ar.sqlite3")


def test_active_runs_counts_only_non_terminal_runs(tmp_path):
    db = _runs_db(tmp_path)
    ids = {}
    for status in ("running", "awaiting_approval", "done", "failed",
                   "stopped", "needs_user"):
        ids[status] = browser_agent.create_run(db, f"task {status}")["id"]
        browser_agent._set_run(db, ids[status], status=status)
    got = browser_agent.active_runs(db)
    assert {r["id"] for r in got} == {ids["running"], ids["awaiting_approval"]}


def test_active_runs_carries_the_chat_link_and_no_task_text(tmp_path):
    db = _runs_db(tmp_path)
    run = browser_agent.create_run(
        db, "log in with hunter2 secret", conversation_id="conv-1")
    got = browser_agent.active_runs(db)
    assert got == [{"id": run["id"], "status": "running",
                    "conversation_id": "conv-1"}]


def test_active_runs_is_capped(tmp_path):
    db = _runs_db(tmp_path)
    for i in range(80):
        browser_agent.create_run(db, f"t{i}")
    assert len(browser_agent.active_runs(db)) == 50


def test_active_runs_empty_is_empty(tmp_path):
    assert browser_agent.active_runs(_runs_db(tmp_path)) == []


def test_api_active_endpoint_shape(tmp_path):
    fake, client = _env(tmp_path)
    try:
        r = client.get("/api/browser-agent/active")
        assert r.status_code == 200
        assert r.json() == {"count": 0, "runs": []}
        db = client.app.state.db
        run = browser_agent.create_run(db, "open a page", conversation_id="c9")
        browser_agent._set_run(db, run["id"], status="awaiting_approval")
        body = client.get("/api/browser-agent/active").json()
        assert body["count"] == 1
        assert body["runs"][0]["status"] == "awaiting_approval"
        assert "task" not in body["runs"][0]
    finally:
        fake.__exit__(None, None, None)


def test_api_active_endpoint_needs_the_token(tmp_path):
    from tests.test_local_voice import _authed_client
    client, auth = _authed_client(tmp_path)
    assert client.get("/api/browser-agent/active", headers=LOCAL).status_code == 401
    assert client.get("/api/browser-agent/active", headers=auth).status_code == 200


# ---- regenerate / edit use the message's bot -----------------------------------

def test_regenerate_uses_the_bot_that_wrote_the_message(tmp_path):
    fake, client = _env(tmp_path)
    try:
        client.patch("/api/bots/coder", json={"instructions": "CODER-RULE-A1"})
        client.patch("/api/bots/researcher", json={"instructions": "RESEARCH-RULE-B2"})
        f1 = _chat(client, message="first", speaker="coder")
        cid = f1["result"]["conversation_id"]
        _chat(client, message="second", conversation_id=cid, speaker="researcher")
        fake.requests.clear()
        r = client.post(f"/api/conversations/{cid}/regenerate")
        assert r.status_code == 202
        _wait_for(client, r.json()["run_id"], "done", timeout=10)
        prompts = _system_prompts(fake)
        assert prompts and all("RESEARCH-RULE-B2" in p for p in prompts)
        assert all("CODER-RULE-A1" not in p for p in prompts)
        msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
        assert [m.get("bot_id") for m in msgs[-2:]] == ["researcher", "researcher"]
    finally:
        fake.__exit__(None, None, None)


def test_regenerate_of_a_coder_message_stays_coder(tmp_path):
    fake, client = _env(tmp_path)
    try:
        client.patch("/api/bots/coder", json={"instructions": "CODER-RULE-A1"})
        f1 = _chat(client, message="only", speaker="coder")
        cid = f1["result"]["conversation_id"]
        fake.requests.clear()
        r = client.post(f"/api/conversations/{cid}/regenerate")
        _wait_for(client, r.json()["run_id"], "done", timeout=10)
        assert all("CODER-RULE-A1" in p for p in _system_prompts(fake))
        msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
        assert [m.get("bot_id") for m in msgs] == ["coder", "coder"]
    finally:
        fake.__exit__(None, None, None)


def test_edit_uses_the_bot_that_wrote_the_message(tmp_path):
    fake, client = _env(tmp_path)
    try:
        client.patch("/api/bots/coder", json={"instructions": "CODER-RULE-A1"})
        f1 = _chat(client, message="draft", speaker="coder")
        cid = f1["result"]["conversation_id"]
        mid = client.get(f"/api/conversations/{cid}").json()["messages"][0]["id"]
        fake.requests.clear()
        r = client.post(f"/api/conversations/{cid}/messages/{mid}/edit",
                        json={"content": "better draft"})
        assert r.status_code == 202, r.text
        _wait_for(client, r.json()["run_id"], "done", timeout=10)
        assert all("CODER-RULE-A1" in p for p in _system_prompts(fake))
    finally:
        fake.__exit__(None, None, None)


def test_regenerate_in_an_untagged_old_thread_is_unchanged(tmp_path):
    fake, client = _env(tmp_path)
    try:
        # old API: no speaker, so no tags and the thread's own bot answers
        r = client.post("/api/chat", json={"message": "hi", "bot_id": "coder"})
        run = _wait_for(client, r.json()["run_id"], "done", timeout=10)
        cid = run["result"]["conversation_id"]
        assert bot_tags.tags_for(client.app.state.db, cid) == {}
        r = client.post(f"/api/conversations/{cid}/regenerate")
        assert r.status_code == 202
        _wait_for(client, r.json()["run_id"], "done", timeout=10)
        assert bot_tags.tags_for(client.app.state.db, cid) == {}
    finally:
        fake.__exit__(None, None, None)


def test_regenerate_with_a_deleted_bot_falls_back_not_crashes(tmp_path):
    fake, client = _env(tmp_path)
    try:
        client.post("/api/bots", json={"name": "Temp", "skills": ["general-assistant"]})
        bots_ = client.get("/api/bots").json()["bots"]
        temp = next(b["id"] for b in bots_ if b["name"] == "Temp")
        f1 = _chat(client, message="hi", speaker=temp)
        cid = f1["result"]["conversation_id"]
        client.request("DELETE", f"/api/bots/{temp}", json={"confirm": True, "confirm_again": True})
        r = client.post(f"/api/conversations/{cid}/regenerate")
        assert r.status_code == 202, r.text
        _wait_for(client, r.json()["run_id"], "done", timeout=10)
    finally:
        fake.__exit__(None, None, None)
