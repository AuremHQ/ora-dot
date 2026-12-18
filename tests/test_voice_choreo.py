"""V6 gaps choreography (Teji GO 2026-12-18 15:56, pack v1.2).

Gap-scenario fixture suite: backchannel max-1, thinking filler >3s,
adaptive endpointing, repair, follow-up ~5s window, presence
pause/resume, barge speech-stop != action-cancel, turn-yield, human
rhythm pauses 300-800ms, dead-air >3s banned. Pure clock-injected
state machine, zero download, zero model.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import voice_choreo as vc

FIXTURES = json.loads(
    (Path(__file__).parent / "voice_fixtures" / "choreo_gaps.json")
    .read_text(encoding="utf-8"))


def test_fixture_suite_covers_all_gap_groups():
    groups = {f["group"] for f in FIXTURES}
    assert {"backchannel", "thinking", "followup", "presence",
            "barge", "turn_yield", "repair"} <= groups
    assert len(FIXTURES) >= 18


@pytest.mark.parametrize("fx", FIXTURES, ids=[f["id"] for f in FIXTURES])
def test_gap_scenarios(fx):
    choreo = vc.VoiceChoreographer()
    events = []
    for step in fx["steps"]:
        do, t = step["do"], float(step["t"])
        if do == "tick":
            events += choreo.tick(t)
        elif do == "user_speech_started":
            events += choreo.user_speech_started(t)
        elif do == "user_utterance_end":
            events += choreo.user_utterance_end(t)
        elif do == "user_utterance":
            events += choreo.user_utterance(t, step.get("text", ""))
        elif do == "thinking_started":
            events += choreo.thinking_started(t)
        elif do == "thinking_done":
            events += choreo.thinking_done(t)
        elif do == "dot_speaking_started":
            events += choreo.dot_speaking_started(
                t, action_running=bool(step.get("action_running")))
        elif do == "dot_finished_speaking":
            events += choreo.dot_finished_speaking(
                t, asked_question=bool(step.get("asked_question")))
        elif do == "barge_in":
            events += choreo.barge_in(t)
        elif do == "presence_pause":
            events += choreo.presence_pause(t, step.get("reason", ""))
        elif do == "presence_resume":
            events += choreo.presence_resume(t)
        else:  # pragma: no cover - fixture typo guard
            raise AssertionError(f"unknown step {do}")
    kinds = [e["kind"] for e in events]
    assert kinds == fx["expect_kinds"], (fx["id"], events)
    for kind, count in fx.get("expect_count", {}).items():
        assert kinds.count(kind) == count, (fx["id"], events)
    for flag, value in fx.get("expect_flags", {}).items():
        assert getattr(choreo, flag) == value, (fx["id"], flag)
    # Har event par type + t_ms lazmi (frontend isi par chalta hai).
    for e in events:
        assert e["type"] == "voice_choreo" and "t_ms" in e


# --- adaptive endpointing ---------------------------------------------------

def test_endpoint_short_complete_command_is_fast():
    ms = vc.endpoint_silence_ms(speech_ms=900, partial="kal meeting rakho")
    assert 500 <= ms <= 800


def test_endpoint_incomplete_trailing_cue_waits_longer():
    fast = vc.endpoint_silence_ms(speech_ms=900, partial="kal meeting rakho")
    slow = vc.endpoint_silence_ms(
        speech_ms=900, partial="kal meeting rakho aur")
    assert slow > fast and slow >= 1600


def test_endpoint_long_utterance_waits_more_than_short():
    short = vc.endpoint_silence_ms(speech_ms=800, partial="haan")
    long = vc.endpoint_silence_ms(
        speech_ms=12000, partial="poori kahani sunata hu")
    assert long > short


def test_endpoint_always_bounded():
    for speech in (0, 300, 5000, 60000):
        for partial in ("", "aur", "kya haal hai?", "theek hai."):
            ms = vc.endpoint_silence_ms(speech_ms=speech, partial=partial)
            assert vc.ENDPOINT_MIN_MS <= ms <= vc.ENDPOINT_MAX_MS


# --- human rhythm pauses / dead-air ban --------------------------------------

def test_rhythm_pauses_300_to_800():
    plan = vc.rhythm_plan("Pehla kaam ho gaya. Dusra chal raha hai, "
                          "thoda time lagega. Kya main aage badhu?")
    assert len(plan) == 3
    for seg in plan[:-1]:
        assert 300 <= seg["pause_after_ms"] <= 800
    assert plan[-1]["pause_after_ms"] == 0


def test_rhythm_question_pause_longer_than_comma():
    plan = vc.rhythm_plan("Ruko, suno. Samajh aaya?")
    assert plan[0]["pause_after_ms"] >= 300
    q = vc.rhythm_plan("Samajh aaya? Theek hai.")
    assert q[0]["pause_after_ms"] > plan[0]["pause_after_ms"]


def test_dead_air_banned_over_3s():
    assert vc.dead_air_breach(last_audio_ms=0, now_ms=2999) is False
    assert vc.dead_air_breach(last_audio_ms=0, now_ms=3001) is True
    # Filler 3s breach se PEHLE due hota hai.
    assert vc.filler_due(last_audio_ms=0, now_ms=2500) is True
    assert vc.filler_due(last_audio_ms=0, now_ms=1000) is False


def test_thinking_filler_milestone_text_present():
    choreo = vc.VoiceChoreographer()
    choreo.thinking_started(0)
    events = choreo.tick(3100)
    assert events[0]["kind"] == "thinking_filler"
    assert events[0]["detail"].strip()
    assert events[0]["milestone"] is True


# --- repair classification -----------------------------------------------------

def test_repair_kinds():
    assert vc.classify_repair("")["kind"] == "garbled"
    assert vc.classify_repair("nahi nahi, matlab kal")["kind"] == \
        "self_correction"
    assert vc.classify_repair("sorry, galat bol diya")["kind"] == \
        "self_correction"
    assert vc.classify_repair("kal meeting rakho") is None


def test_cancel_words_only_explicit():
    assert vc.is_explicit_cancel("kaam band karo, cancel kar do")
    assert vc.is_explicit_cancel("stop the task")
    assert not vc.is_explicit_cancel("ruko, English mein batao")
    assert not vc.is_explicit_cancel("bas, itna hi kaafi hai")


# --- wiring: LiveVoiceSession ---------------------------------------------------

def _session():
    from ora_dot.live_voice import LiveVoiceSession, UnavailableSTT, UnavailableTTS
    s = LiveVoiceSession(UnavailableSTT(), UnavailableTTS())
    s.start()
    return s


def test_session_has_choreo_and_presence_interface():
    s = _session()
    assert s.presence_pause("user_left")["paused"] is True
    assert s.feed_mic(b"\x00\x00" * 320) == []
    assert s.presence_resume()["paused"] is False
    assert s.status()["choreo"]["presence_paused"] is False


def test_session_barge_stops_speech_not_action():
    from ora_dot.live_voice import STATE_SPEAKING

    stopped = []
    s = _session()
    s._on_stop_run = lambda: stopped.append(True)
    s.state = STATE_SPEAKING
    s.choreo.dot_speaking_started(0, action_running=True)
    s._on_gate_trip()
    # Speech ruk gayi (confirming), lekin action cancel NAHI hua.
    assert stopped == []
    kinds = []
    while not s.events.empty():
        kinds.append(s.events.get_nowait()["type"])
    assert "voice_choreo" in kinds
    assert s.choreo.action_running is True


def test_session_followup_window_opens_after_speaking():
    s = _session()
    s._finish_speaking(0.0, 0.0, 0.0, 10.0)  # not speaking: no-op guard
    from ora_dot.live_voice import STATE_SPEAKING
    s.state = STATE_SPEAKING
    s.controller.start_speaking()
    s._finish_speaking(0.0, 0.0, 0.0, 10.0)
    kinds = []
    while not s.events.empty():
        ev = s.events.get_nowait()
        if ev["type"] == "voice_choreo":
            kinds.append(ev["kind"])
    assert "followup_open" in kinds
