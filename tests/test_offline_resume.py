"""Offline auto-resume (Teji, 2026-12-17): kaam offline/restart par ruke
to online aate hi wahi kaam khud resume ho, bina user ke kahe.

Chain: ruka kaam -> persistent queue -> online detect -> auto-resume
wahi checkpoint se -> result chat. Approval gate bypass NAHI, ho chuke
external steps dobara NAHI, max 3 attempts, duplicate online event par
ek hi resume.
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import offline_resume as orr


def _queue(tmp_path, **kw):
    kw.setdefault("retry_delay_s", 0)
    return orr.ResumeQueue(tmp_path / "offline_resume_queue.json", **kw)


def test_persist_survives_restart_new_instance_same_file(tmp_path):
    q = _queue(tmp_path)
    item = q.enqueue(task="report banao", conversation_id="c1",
                     bot_id="main", run_id="run-1", attempts=1,
                     status="running")
    # Restart: nayi instance, wahi file — kaam yaad hai.
    q2 = _queue(tmp_path)
    got = q2.get(item["id"])
    assert got is not None
    assert got["task"] == "report banao"
    assert got["conversation_id"] == "c1"
    assert got["bot_id"] == "main"
    assert got["status"] == "running"
    assert got["attempts"] == 1
    assert got["created_at"] and got["updated_at"]
    # File valid JSON hai, koi .tmp bacha nahi (atomic write).
    json.loads((tmp_path / "offline_resume_queue.json").read_text())
    assert not list(tmp_path.glob("*.tmp"))


def test_enqueue_dedupes_same_run_and_masks_secrets(tmp_path):
    q = _queue(tmp_path)
    a = q.enqueue(task="key sk-1234567890abcdefghij use karo",
                  run_id="run-9", status="running")
    b = q.enqueue(task="key sk-1234567890abcdefghij use karo",
                  run_id="run-9", status="running")
    assert a["id"] == b["id"]
    assert len(q.list()) == 1
    raw = (tmp_path / "offline_resume_queue.json").read_text()
    assert "sk-1234567890abcdefghij" not in raw


def test_offline_queue_online_transition_resumes_exactly_once(tmp_path):
    q = _queue(tmp_path)
    q.enqueue(task="kaam A", conversation_id="c1")
    q.enqueue(task="kaam B", conversation_id="c2")
    ran = []

    async def executor(item):
        ran.append(item["task"])
        return {"ok": True}

    engine = orr.ResumeEngine(q, executor)
    # Offline: kuch nahi chalta.
    asyncio.run(engine.observe_online(False))
    assert ran == []
    # Online transition: dono ek-ek karke, order me.
    out = asyncio.run(engine.observe_online(True))
    assert ran == ["kaam A", "kaam B"]
    assert out["done"] == 2
    assert [i["status"] for i in q.list()] == ["done", "done"]
    # Dobara online event: kuch dobara nahi chalta.
    asyncio.run(engine.observe_online(True))
    assert ran == ["kaam A", "kaam B"]


def test_duplicate_online_events_single_resume(tmp_path):
    q = _queue(tmp_path)
    q.enqueue(task="sirf ek baar")
    ran = []

    async def executor(item):
        ran.append(item["id"])
        await asyncio.sleep(0.05)
        return {"ok": True}

    engine = orr.ResumeEngine(q, executor)

    async def both():
        # Do online events ek saath (poller + startup race).
        return await asyncio.gather(engine.observe_online(True),
                                    engine.observe_online(True),
                                    engine.drain())

    asyncio.run(both())
    assert len(ran) == 1
    assert q.list()[0]["status"] == "done"


def test_crash_mid_run_resume_from_checkpoint_not_done_steps(tmp_path):
    q = _queue(tmp_path)
    item = q.enqueue(task="3 step wala kaam", attempts=1,
                     status="running")
    q.update_checkpoint(item["id"], completed_step="step-1 email bheja")
    q.update_checkpoint(item["id"], completed_step="step-2 file bani")
    # Crash + restart: running item wapas queued, checkpoint salamat.
    q2 = _queue(tmp_path)
    assert q2.recover_interrupted() == 1
    got = q2.get(item["id"])
    assert got["status"] == "queued"
    assert got["checkpoint"]["completed_steps"] == [
        "step-1 email bheja", "step-2 file bani"]
    seen = []

    async def executor(it):
        seen.append(it)
        return {"ok": True}

    asyncio.run(orr.ResumeEngine(q2, executor).drain())
    # Executor ko checkpoint mila — ho chuke steps dobara nahi honge,
    # resume note unhe naam lekar rokta hai.
    note = orr.build_resume_note(seen[0])
    assert "step-1 email bheja" in note
    assert "dobara mat" in note
    assert "3 step wala kaam" in note
    assert q2.get(item["id"])["status"] == "done"


def test_max_attempts_stop(tmp_path):
    q = _queue(tmp_path)
    item = q.enqueue(task="hamesha fail")
    calls = []

    async def executor(it):
        calls.append(it["attempts"])
        return {"ok": False, "retryable": True, "error": "ollama down"}

    engine = orr.ResumeEngine(q, executor)
    for _ in range(5):
        asyncio.run(engine.drain())
    assert calls == [1, 2, 3]          # max 3, phir ruk gaya
    got = q.get(item["id"])
    assert got["status"] == "failed"
    assert got["attempts"] == 3


def test_approval_step_not_auto_executed(tmp_path):
    q = _queue(tmp_path)
    item = q.enqueue(task="delete karo", approval_required=True)
    ran = []

    async def executor(it):
        ran.append(it["id"])
        return {"ok": True}

    out = asyncio.run(orr.ResumeEngine(q, executor).drain())
    assert ran == []                    # gate bypass NAHI
    assert out["done"] == 0
    got = q.get(item["id"])
    assert got["status"] == "queued"
    assert got["blocked_reason"] == "approval"


def test_executor_approval_card_hands_off_not_retried(tmp_path):
    # Resume ke dauraan card khula: kaam card ke paas gaya, approval
    # resume (AR-1) aage badhayega — queue use dobara nahi chalati.
    q = _queue(tmp_path)
    item = q.enqueue(task="shell chalao")
    calls = []

    async def executor(it):
        calls.append(1)
        return {"ok": False, "approval_required": True}

    engine = orr.ResumeEngine(q, executor)
    asyncio.run(engine.drain())
    asyncio.run(engine.drain())
    assert len(calls) == 1
    got = q.get(item["id"])
    assert got["status"] == "done"
    assert "approval" in (got["checkpoint"].get("note") or "")


def test_startup_recovers_and_resumes_when_online(tmp_path):
    q = _queue(tmp_path)
    q.enqueue(task="restart wala", attempts=1, status="running")
    ran = []

    async def executor(it):
        ran.append(it["task"])
        return {"ok": True}

    engine = orr.ResumeEngine(q, executor, is_online=lambda: True)
    asyncio.run(engine.startup())
    assert ran == ["restart wala"]
    assert q.list()[0]["status"] == "done"


def test_startup_offline_waits_then_online_resumes(tmp_path):
    q = _queue(tmp_path)
    q.enqueue(task="wait wala", attempts=1, status="running")
    online = {"v": False}
    ran = []

    async def executor(it):
        ran.append(it["task"])
        return {"ok": True}

    engine = orr.ResumeEngine(q, executor,
                              is_online=lambda: online["v"])
    asyncio.run(engine.startup())
    assert ran == []
    online["v"] = True
    asyncio.run(engine.observe_online(True))
    assert ran == ["wait wala"]


def test_corrupt_queue_file_does_not_crash(tmp_path):
    path = tmp_path / "offline_resume_queue.json"
    path.write_text("{not json", encoding="utf-8")
    q = orr.ResumeQueue(path, retry_delay_s=0)
    assert q.list() == []
    item = q.enqueue(task="naya kaam")
    assert q.get(item["id"])["task"] == "naya kaam"


def test_sequential_one_at_a_time(tmp_path):
    q = _queue(tmp_path)
    for n in range(3):
        q.enqueue(task=f"kaam {n}")
    live = {"now": 0, "peak": 0}

    async def executor(it):
        live["now"] += 1
        live["peak"] = max(live["peak"], live["now"])
        await asyncio.sleep(0.01)
        live["now"] -= 1
        return {"ok": True}

    asyncio.run(orr.ResumeEngine(q, executor).drain())
    assert live["peak"] == 1            # GPU single — ek-ek karke


@pytest.mark.parametrize("bad", ["", "   ", None])
def test_empty_task_refused(tmp_path, bad):
    q = _queue(tmp_path)
    with pytest.raises(ValueError):
        q.enqueue(task=bad)


def test_chat_offline_fail_queues_then_online_resumes_in_chat(tmp_path):
    """Poori chain asli API se: chat -> Ollama down -> queue ->
    online -> khud resume -> jawab usi chat me, user message
    dobara nahi banta."""
    import sys
    import time
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                           / "backend"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ora_dot.models import OllamaError
    from test_local_voice import _authed_client

    class Flaky:
        def __init__(self):
            self.online = False
            self.prompts = []

        def is_available(self):
            return self.online

        def chat(self, messages, tools=None, model=None):
            self.prompts.append([dict(m) for m in messages])
            if not self.online:
                raise OllamaError(
                    "cannot reach Ollama at http://localhost:11434")
            return {"role": "assistant",
                    "content": "Resume ho gaya, kaam pura."}

    client, headers = _authed_client(tmp_path)
    with client:
        flaky = Flaky()
        client.app.state.adapter = flaky
        queue = client.app.state.offline_queue
        queue.retry_delay_s = 0
        r = client.post("/api/chat", headers=headers,
                        json={"message": "mujhe ek report chahiye"})
        assert r.status_code == 202, r.text
        run_id = r.json()["run_id"]
        end = time.time() + 15
        while time.time() < end:
            run = client.get(f"/api/chat/runs/{run_id}",
                             headers=headers).json()
            if run["status"] in ("done", "error", "cancelled"):
                break
            time.sleep(0.05)
        items = queue.list()
        assert len(items) == 1, items
        assert items[0]["status"] == "queued"      # offline: ruka
        assert items[0]["attempts"] == 1
        cid = items[0]["conversation_id"]
        assert cid
        # Online aaya — bina user ke kahe resume.
        flaky.online = True
        engine = client.app.state.offline_engine
        out = client.portal.call(engine.observe_online, True)
        assert out["done"] == 1, out
        item = queue.list()[0]
        assert item["status"] == "done"
        assert item["attempts"] == 2
        db = client.app.state.db
        rows = db.query(
            "SELECT role, content FROM messages "
            "WHERE conversation_id = ? ORDER BY id", (cid,))
        users = [x for x in rows if x["role"] == "user"]
        assert len(users) == 1                     # duplicate nahi
        assert any("Resume ho gaya" in x["content"] for x in rows
                   if x["role"] == "assistant")
