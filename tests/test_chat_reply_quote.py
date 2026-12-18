"""Reply-quote chain (Teji, 2026-12-17 23:07 + 23:08): reply toggle
click -> ek line ka quote box -> send par quote reference backend ->
agent ke prompt/context me quoted response -> agent usi ke baare me
jawab de sake. Fake adapter prompts record karta hai, asal model
nahi chalta; payload se prompt tak ka rasta yahi prove hota hai.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.config import Settings
from ora_dot.database import Database


class RecordingAdapter:
    def __init__(self):
        self.seen_prompts: list[list[dict]] = []

    def chat(self, messages, tools=None, model=None):
        self.seen_prompts.append(list(messages))
        return {"role": "assistant", "content": "Fake reply here."}


def _client(tmp_path, adapter):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    from ora_dot import skills

    app.state.skills = skills.load_skills()
    app.state.adapter = adapter
    return TestClient(app)


def _wait_done(client, run_id, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = client.get(f"/api/chat/runs/{run_id}").json()
        if run["status"] in ("done", "error", "cancelled"):
            return run
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} did not finish")


def _seed_conversation(client):
    r = client.post("/api/chat", json={"message": "pehla sawal"})
    assert r.status_code == 202, r.text
    run = _wait_done(client, r.json()["run_id"])
    cid = run["result"]["conversation_id"]
    msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
    assistant = [m for m in msgs if m["role"] == "assistant"][-1]
    return cid, assistant


def test_reply_to_reaches_agent_prompt(tmp_path):
    adapter = RecordingAdapter()
    client = _client(tmp_path, adapter)
    cid, assistant = _seed_conversation(client)
    adapter.seen_prompts.clear()

    r = client.post("/api/chat", json={
        "message": "is jawab ka matlab?",
        "conversation_id": cid,
        "reply_to": {"message_id": assistant["id"],
                     "snippet": "Fake reply here."},
    })
    assert r.status_code == 202, r.text
    run = _wait_done(client, r.json()["run_id"])
    assert run["status"] == "done", run

    prompt_text = "\n".join(
        str(m.get("content", "")) for m in adapter.seen_prompts[-1])
    # Quoted response agent context me hai, aur user ka sawal bhi.
    assert "Fake reply here." in prompt_text
    assert "is jawab ka matlab?" in prompt_text
    # Quote ka nishan saaf hai taaki agent samjhe kis par reply hai.
    # (History me purana jawab waise bhi hota hai — marker hi proof
    # hai ki quote alag se context me gaya.)
    assert "Replying to" in prompt_text


def test_reply_to_foreign_message_id_ignored(tmp_path):
    """Dusri conversation ka message_id quote nahi ban sakta —
    snippet bhi tab server ke asal content se nahi bharta."""
    adapter = RecordingAdapter()
    client = _client(tmp_path, adapter)
    cid, _assistant = _seed_conversation(client)
    adapter.seen_prompts.clear()

    r = client.post("/api/chat", json={
        "message": "ye kya hai?",
        "conversation_id": cid,
        "reply_to": {"message_id": 999999,
                     "snippet": "CHORI-KA-SNIPPET"},
    })
    assert r.status_code == 202, r.text
    run = _wait_done(client, r.json()["run_id"])
    assert run["status"] == "done", run
    prompt_text = "\n".join(
        str(m.get("content", "")) for m in adapter.seen_prompts[-1])
    assert "CHORI-KA-SNIPPET" not in prompt_text


def test_no_reply_to_normal_flow(tmp_path):
    adapter = RecordingAdapter()
    client = _client(tmp_path, adapter)
    cid, _assistant = _seed_conversation(client)
    adapter.seen_prompts.clear()

    r = client.post("/api/chat", json={
        "message": "normal sawal", "conversation_id": cid})
    assert r.status_code == 202, r.text
    run = _wait_done(client, r.json()["run_id"])
    assert run["status"] == "done", run
    prompt_text = "\n".join(
        str(m.get("content", "")) for m in adapter.seen_prompts[-1])
    assert "normal sawal" in prompt_text
    assert "Replying to" not in prompt_text
