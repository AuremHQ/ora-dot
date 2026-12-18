"""Lane B voice task-loop: command -> intent -> route -> execute ->
milestone -> detailed final. 20-command fixture suite (fast-path,
multi-step, hard-gate guest haan=NO, fail-honest). No download, no
model: executor is injected, routing reuses intent_rules."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import voice_task_loop as vtl

FIXTURES = json.loads(
    (Path(__file__).parent / "voice_fixtures" / "taskloop_20.json")
    .read_text(encoding="utf-8"))


def test_fixture_suite_is_20_with_all_groups():
    assert len(FIXTURES) == 20
    groups = {f["group"] for f in FIXTURES}
    assert {"fast_path", "route", "multi_step", "hard_gate_guest",
            "fail_honest"} <= groups


@pytest.mark.parametrize("fx", FIXTURES, ids=[f["id"] for f in FIXTURES])
def test_20_voice_commands(fx):
    calls = []

    def executor(step):
        calls.append(step)
        if fx["executor"] == "raise":
            raise RuntimeError("disk band hai")
        if fx["executor"] == "empty":
            return {"status": "failed", "reply": ""}
        return {"status": "done", "reply": f"ho gaya: {step['text']}"}

    milestones = []
    out = vtl.run_voice_command(
        fx["transcript"], role=fx["role"], executor=executor,
        emit=milestones.append,
        pending_gate=fx.get("pending_gate"))

    assert out["status"] == fx["expect_status"], out
    assert out["route"] == fx["expect_route"], out
    if fx["executor"] == "none":
        assert calls == [], "fast/gate/clarify par executor nahi chalna"
    if "expect_steps" in fx:
        assert out["steps_total"] == fx["expect_steps"]
        assert len(calls) == fx["expect_steps"]
    if "expect_gate" in fx:
        assert out["gate"] == fx["expect_gate"]
    # Milestone chain har command par: heard -> intent -> routed -> final
    kinds = [m["kind"] for m in milestones]
    assert kinds[0] == "heard" and kinds[-1] == "final"
    assert "intent" in kinds and "routed" in kinds
    # Detailed final: khali kabhi nahi, status sach bolta hai
    assert out["reply"].strip() and out["spoken"].strip()
    if fx["expect_status"] == "failed":
        assert "nahi" in out["reply"].lower() or "fail" in out["reply"].lower()
        assert "ho gaya" not in out["reply"]
    if fx["expect_status"] == "blocked":
        assert "approval" in out["reply"].lower()


def test_guest_haan_never_approves_even_with_token_words():
    for role in ("guest", "member"):
        out = vtl.run_voice_command(
            "haan bilkul kar do", role=role, pending_gate="money",
            executor=lambda s: {"status": "done", "reply": "paid"})
        assert out["status"] == "blocked"
        assert out["gate"] == "money"


def test_owner_haan_alone_is_not_card_approval():
    out = vtl.run_voice_command(
        "haan", role="owner", pending_gate="money",
        executor=lambda s: {"status": "done", "reply": "paid"})
    assert out["status"] == "blocked"


def test_gate_keys_match_autonomy_hard_gates():
    from ora_dot import autonomy
    assert set(vtl.HARD_GATE_KINDS) == set(autonomy.HARD_GATES)


def test_multi_step_partial_failure_is_honest():
    seen = []

    def executor(step):
        seen.append(step["text"])
        # V9 retry max2: step 2 har attempt fail, tabhi partial fail.
        if "note" in step["text"]:
            return {"status": "failed", "reply": ""}
        return {"status": "done", "reply": "ok"}

    out = vtl.run_voice_command(
        "downloads files list karo phir note banao phir summary batao",
        role="owner", executor=executor)
    assert out["status"] == "failed"
    assert out["steps_done"] == 1 and out["steps_total"] == 3
    # step1 x1 + step2 x3 (1 + retry max2); step3 kabhi nahi chala.
    assert len(seen) == 4 and out["attempts"] == 4
    assert not any("summary" in t for t in seen)


def test_plan_is_pure_and_fast_path_needs_no_executor():
    plan = vtl.plan_voice_command("kya time hua", role="owner")
    assert plan["route"] == "fast_path" and plan["gate"] is None


def test_live_voice_wiring_gate_never_reaches_agent():
    """Wiring proof: hard-gate voice command par run_chat_fn call
    nahi hota, milestone events aate hain, detailed reply text me
    jaata hai. TTS unavailable hai to error event sach bolega."""
    import asyncio

    from ora_dot import live_voice

    calls = []

    async def run_chat(transcript, conv, addendum):
        calls.append(transcript)
        return {"reply": "agent reply", "status": "done"}

    async def main():
        session = live_voice.LiveVoiceSession(
            live_voice.UnavailableSTT(), live_voice.UnavailableTTS(),
            settings={"role": "guest"})
        session.start()
        assert session.start_turn(
            "ye phone kharid lo payment kar do", run_chat)
        await session._turn_task
        events = []
        while not session.events.empty():
            events.append(session.events.get_nowait())
        return events

    events = asyncio.run(main())
    assert calls == [], "hard-gate agent tak gaya — gate toota"
    kinds = [e.get("kind") for e in events
             if e.get("type") == "voice_milestone"]
    assert kinds == ["intent", "routed", "final"], kinds
    replies = [e["text"] for e in events
               if e.get("type") == "reply_text"]
    assert replies and "hard-gate" in replies[0]
    assert "approval" in replies[0].lower()
