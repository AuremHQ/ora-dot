"""SELF-KNOWLEDGE TRUTH PACK Phase F5 — BUSY/QUEUE honest.

Chain: user poochhe / UI dekhe "kaam chal raha hai ya queue me hai?"
-> GET /api/chat/runs busy-flag + asli running/queued counts deta hai
-> har run entry existing public() shape hi hai (duplicate shape nahi)
-> slot na mila run "queued" hi dikhta hai, jhootha "running" nahi
-> HOUSE_RULES rule 16: pehli line sach, fake parallel lines banned.
Real parallel subagents is phase ke scope se bahar hain.
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import skills
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.house_rules import HOUSE_RULES


class SlowAdapter:
    """Har chunk der se — pehla run slot pakde rakhta hai, dusra queue me."""

    def __init__(self, delay=3.0):
        self.delay = delay

    def is_available(self):
        return True

    def list_models(self):
        return [{"name": "qwen3:8b"}]

    def ps(self):
        return []

    async def achat_stream(self, messages, tools=None, model=None):
        await asyncio.sleep(self.delay)
        yield {"role": "assistant", "content": "done",
               "tool_calls": [], "done": True}

    async def achat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "done"}


def _client(tmp_path, adapter):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    app.state.adapter = adapter
    client = TestClient(app)
    client.__enter__()
    return client


def _wait_state(client, predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = client.get("/api/chat/runs").json()
        if predicate(last):
            return last
        time.sleep(0.05)
    raise AssertionError(f"queue state kabhi sach nahi hua; last: {last}")


def test_idle_state_sach_busy_false(tmp_path):
    client = _client(tmp_path, SlowAdapter())
    r = client.get("/api/chat/runs")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["busy"] is False
    assert d["running_count"] == 0
    assert d["queued_count"] == 0
    assert d["runs"] == []


def test_busy_aur_queued_state_sach_public_shape(tmp_path):
    client = _client(tmp_path, SlowAdapter())
    first = client.post("/api/chat", json={"message": "pehla kaam"})
    assert first.status_code == 202, first.text
    first_id = first.json()["run_id"]
    second = client.post("/api/chat", json={"message": "dusra kaam"})
    assert second.status_code == 202, second.text
    second_id = second.json()["run_id"]
    try:
        d = _wait_state(
            client,
            lambda s: s.get("running_count") == 1
            and s.get("queued_count") == 1)
        assert d["busy"] is True
        by_id = {r["run_id"]: r for r in d["runs"]}
        assert set(by_id) == {first_id, second_id}
        # Slot wala sach me running, slot ka intezaar wala queued —
        # dusra run jhootha "running" kabhi nahi dikhta.
        assert by_id[first_id]["status"] == "running"
        assert by_id[second_id]["status"] == "queued"
        assert by_id[second_id]["stage"] == "queued"
        # Existing public() shape hi reuse — koi duplicate shape nahi:
        # single-run endpoint aur list entry ke keys bilkul same.
        single = client.get(f"/api/chat/runs/{second_id}").json()
        assert set(by_id[second_id]) == set(single)
        assert single["status"] == "queued"
    finally:
        client.post(f"/api/chat/runs/{second_id}/stop")
        client.post(f"/api/chat/runs/{first_id}/stop")
    _wait_state(client, lambda s: s.get("busy") is False)


def test_prompt_rule_busy_queue_pehli_line_sach():
    for phrase in (
        "BUSY/QUEUE",
        "first line",
        "one run at a time",
        "queued",
        "never claim",
        "parallel",
        "subagents",
        "background",
    ):
        assert phrase in HOUSE_RULES, phrase
