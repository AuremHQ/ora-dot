"""V9 voice task-loop (Teji 2026-12-18 15:56, pack v1.2) — #363 ke
upar baki hissa: route tool/skill/file/GitHub/browser, fast-path
time/date/timer/open-app, multi-step pehla milestone <=2s, detailed
final proof/next, hard-gate HIGH speaker ya typed PIN, fail-honest
retry max2, barge se task cancel nahi, recap.

Skill/tool naam guess nahi: registry (skills.load_skills +
skills.KNOWN_TOOLS) se bandhe hain. Download 0, executor injected.
"""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import skills
from ora_dot import voice_task_loop as vtl

FIXTURES = json.loads(
    (Path(__file__).parent / "voice_fixtures" / "taskloop_v9_20.json")
    .read_text(encoding="utf-8"))


def test_v9_fixture_suite_is_20_with_all_groups():
    assert len(FIXTURES) == 20
    groups = {f["group"] for f in FIXTURES}
    assert {"fast_path", "route", "multi_step_barge", "hard_gate",
            "retry", "recap"} <= groups


@pytest.mark.parametrize("fx", FIXTURES, ids=[f["id"] for f in FIXTURES])
def test_v9_20_voice_commands(fx):
    calls = []

    def executor(step):
        calls.append(step)
        mode = fx["executor"]
        if mode == "fail_twice_then_ok" and len(calls) <= 2:
            return {"status": "failed", "reply": "",
                    "error": "temporary band"}
        if mode == "always_fail":
            raise RuntimeError("disk band hai")
        return {"status": "done", "reply": f"ho gaya: {step['text']}"}

    barge = threading.Event()
    if fx.get("barge"):
        barge.set()
    milestones = []
    out = vtl.run_voice_command(
        fx["transcript"], role=fx["role"], executor=executor,
        emit=milestones.append, pending_gate=fx.get("pending_gate"),
        auth=fx.get("auth"), last_result=fx.get("last_result"),
        barge_event=barge)

    assert out["status"] == fx["expect_status"], out
    if "expect_route" in fx:
        assert out["route"] == fx["expect_route"], out
    if "expect_intent" in fx:
        assert out["intent"] == fx["expect_intent"], out
    if fx["executor"] == "none":
        assert calls == [], "fast/gate/clarify par executor nahi chalna"
    if "expect_steps" in fx:
        assert out["steps_total"] == fx["expect_steps"]
        assert out["steps_done"] == fx["expect_steps"]
    if "expect_kind" in fx:
        assert out["steps"][0]["kind"] == fx["expect_kind"], out
    if "expect_tool" in fx:
        assert out["steps"][0]["tool"] == fx["expect_tool"], out
    if "expect_duration_seconds" in fx:
        assert out["steps"][0]["duration_seconds"] == \
            fx["expect_duration_seconds"], out
    if "expect_app" in fx:
        assert out["steps"][0]["app"] == fx["expect_app"], out
    if "expect_auth" in fx:
        assert out["auth"] == fx["expect_auth"], out
    if "expect_attempts" in fx:
        assert out["attempts"] == fx["expect_attempts"], out
        assert len(calls) == fx["expect_attempts"]
    if "expect_reply_contains" in fx:
        assert fx["expect_reply_contains"] in out["reply"], out
    # Detailed final har command par: proof + next + recap, khali nahi.
    assert out["proof"], out
    assert out["next_step"].strip(), out
    assert out["recap"].strip(), out
    assert "Proof:" in out["reply"] and "Next:" in out["reply"], out
    # Pehla milestone <=2s budget, sach timing ke saath.
    assert out["first_milestone_ms"] <= 2000, out
    assert out["first_milestone_within_budget"] is True, out
    kinds = [m["kind"] for m in milestones]
    assert kinds[0] == "heard" and kinds[-1] == "final", kinds
    assert all("at_ms" in m for m in milestones)
    if fx.get("barge"):
        assert "barge_ignored" in kinds, kinds
        assert out["status"] == "done", "barge se task cancel nahi"
    if fx["expect_status"] == "failed":
        assert "nahi" in out["reply"].lower()
        assert "ho gaya:" not in out["reply"]


def test_route_names_exist_in_real_registry():
    """Route naam asal registry se: skill hai to load_skills me,
    tool hai to KNOWN_TOOLS me — guess kiya naam RED karega."""
    registry = skills.load_skills()
    for fx in FIXTURES:
        plan = vtl.plan_voice_command(
            fx["transcript"], role=fx["role"],
            pending_gate=fx.get("pending_gate"), auth=fx.get("auth"))
        for step in plan["steps"]:
            route = step["route"]
            assert route in registry or route in skills.KNOWN_TOOLS, \
                (fx["id"], route)
            if step.get("tool"):
                assert step["tool"] in skills.KNOWN_TOOLS, step
            if step.get("skill"):
                assert step["skill"] in registry, step


def test_guest_high_speaker_and_pin_still_blocked():
    for auth in ({"speaker_confidence": 0.99},
                 {"typed_pin_verified": True}):
        out = vtl.run_voice_command(
            "ye phone kharid lo payment kar do", role="guest",
            auth=auth,
            executor=lambda s: {"status": "done", "reply": "paid"})
        assert out["status"] == "blocked", out


def test_no_auth_hard_gate_blocked_and_pin_never_echoed():
    out = vtl.run_voice_command(
        "ye phone kharid lo payment kar do", role="owner",
        auth={"typed_pin": "1234"},
        executor=lambda s: {"status": "done", "reply": "paid"})
    assert out["status"] == "blocked", "raw PIN auth nahi hai"
    assert "1234" not in json.dumps(out)


def test_retry_never_exceeds_two_and_cancelled_not_retried():
    calls = []

    def cancelled(step):
        calls.append(step)
        return {"status": "cancelled", "reply": ""}

    out = vtl.run_voice_command(
        "downloads files list karo", role="owner", executor=cancelled)
    assert out["status"] == "failed" and len(calls) == 1
    assert vtl.MAX_RETRIES == 2


def test_explicit_stop_cancels_but_barge_does_not():
    stop = threading.Event()
    stop.set()
    out = vtl.run_voice_command(
        "downloads files list karo phir note banao", role="owner",
        executor=lambda s: {"status": "done", "reply": "ok"},
        stop_event=stop)
    assert out["status"] == "cancelled", out
    assert out["steps_done"] == 0


def test_first_milestone_before_slow_executor_finishes():
    seen_at = []

    def slow(step):
        time.sleep(0.3)
        return {"status": "done", "reply": "ok"}

    t0 = time.monotonic()
    out = vtl.run_voice_command(
        "downloads files list karo phir note banao", role="owner",
        executor=slow,
        emit=lambda m: seen_at.append(
            (m["kind"], time.monotonic() - t0)))
    assert out["status"] == "done"
    assert seen_at[0][0] == "heard" and seen_at[0][1] < 0.3
    assert out["first_milestone_ms"] <= 2000


def test_timer_and_open_app_without_executor_fail_honest():
    for text in ("5 minute ka timer lagao", "notepad kholo"):
        out = vtl.run_voice_command(text, role="owner", executor=None)
        assert out["status"] == "failed", out
        assert "nahi" in out["reply"].lower()


def test_recap_without_last_result_is_honest():
    out = vtl.run_voice_command("recap batao", role="owner")
    assert out["status"] == "clarify", out
    assert "koi" in out["reply"].lower()


def test_live_voice_barge_stops_speech_not_task():
    """Barge = awaaz band, task cancel nahi: on_stop_run (agent run
    kill) barge par call nahi hota, playback stop hota hai."""
    from ora_dot import live_voice

    stopped_runs, playback_stops = [], []
    session = live_voice.LiveVoiceSession(
        live_voice.UnavailableSTT(), live_voice.UnavailableTTS(),
        settings={"role": "owner"},
        on_stop_run=lambda: stopped_runs.append(1),
        on_playback_stop=lambda: playback_stops.append(1))
    session.start()
    session.state = "speaking"
    session.controller.start_speaking()
    loud = b"\x00\x40" * 320
    events = session.feed_mic(loud) + session.feed_mic(loud)
    assert events and events[0]["reason"] == "barge_in"
    assert playback_stops == [1]
    assert stopped_runs == [], "barge ne task cancel kiya — V9 toota"


def test_live_voice_timer_goes_to_agent_not_fake_fast_done():
    """Timer fast-path intent hai par asal schedule agent ke
    schedule_task tool se hoga — live me jhootha 'timer lag gaya'
    nahi, agent path + milestone."""
    import asyncio

    from ora_dot import live_voice

    calls = []

    async def run_chat(transcript, conv, addendum):
        calls.append(transcript)
        return {"reply": "Timer set kar diya.", "status": "done"}

    async def main():
        session = live_voice.LiveVoiceSession(
            live_voice.UnavailableSTT(), live_voice.UnavailableTTS(),
            settings={"role": "owner"})
        session.start()
        assert session.start_turn(
            "5 minute ka timer lagao", run_chat)
        await session._turn_task
        events = []
        while not session.events.empty():
            events.append(session.events.get_nowait())
        return events

    events = asyncio.run(main())
    assert calls == ["5 minute ka timer lagao"]
    kinds = [e.get("kind") for e in events
             if e.get("type") == "voice_milestone"]
    assert kinds[:2] == ["intent", "routed"], kinds
    assert "executing" in kinds, kinds
    first = next(e for e in events
                 if e.get("type") == "voice_milestone")
    assert first["at_ms"] <= 2000, first
