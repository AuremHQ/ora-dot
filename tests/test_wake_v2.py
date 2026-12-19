"""WAKE v2 + VISUAL VAD fixtures (VOICE+VISION pack v1.2, V2 lane,
Teji GO 2026-12-18 15:56 EST).

No mic, no camera, no MediaPipe download: every signal is a fixture.
The real camera/landmark engine needs a separate download GO; until
then the gate must honestly run voice-only when no visual signal
exists. G7 real-voice proof comes later, on the PC.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import wake_v2
from ora_dot.wake_v2 import (
    PresenceSignal,
    VisualSignal,
    WakeGate,
    camera_default_on,
    evaluate_privacy_suite,
    lip_motion_score,
    run_soak_fixture,
)


def _gate(**kw):
    return WakeGate(**kw)


def _good(**over):
    kw = {"transcript": "hey dot", "confidence": 0.92, "burst_ms": 520}
    kw.update(over)
    return kw


# --- wake phrases -------------------------------------------------------

def test_all_three_wake_phrases_accept():
    for phrase in ("hey dot", "okay dot", "hello dot"):
        d = _gate().decide(**_good(transcript=phrase))
        assert d.accepted, (phrase, d)
        assert d.phrase == phrase


def test_phrase_with_command_and_punctuation_accepts():
    d = _gate().decide(**_good(transcript="Hey Dot, time kya hai?", burst_ms=700))
    assert d.accepted and d.command == "time kya hai"


def test_bare_dot_is_banned():
    for text in ("dot", "dot suno", "Dot, gaana lagao"):
        d = _gate().decide(**_good(transcript=text))
        assert not d.accepted and d.reason == "bare_dot_banned", (text, d)


def test_hey_dog_false_wake_fixture_rejected():
    # The named false-wake: "hey dog" must never wake Dot, at any
    # confidence, with a perfect burst.
    for text in ("hey dog", "hey dogs", "okay dog", "hello doggy"):
        d = _gate().decide(**_good(transcript=text, confidence=0.99))
        assert not d.accepted, (text, d)


def test_other_near_misses_rejected():
    for text in ("hey dots", "hey dotty", "a dot", "hey", "okay google",
                 "hello doctor", "hey dot com"):
        # "hey dot com" is a phrase match only if followed by a real
        # command boundary; "com" glued to the name is not a command.
        d = _gate().decide(**_good(transcript=text))
        if text == "hey dot com":
            assert not d.accepted, (text, d)
        else:
            assert not d.accepted, (text, d)


# --- two-factor: confidence + ~0.5 s speech burst -----------------------

def test_low_confidence_rejected_even_with_good_burst():
    d = _gate().decide(**_good(confidence=0.40))
    assert not d.accepted and d.reason == "low_confidence"


def test_short_burst_click_rejected_even_with_high_confidence():
    d = _gate().decide(**_good(burst_ms=90))
    assert not d.accepted and d.reason == "burst_too_short"


def test_overlong_burst_is_a_sentence_not_a_wake():
    d = _gate().decide(**_good(burst_ms=4000))
    assert not d.accepted and d.reason == "burst_too_long"


def test_both_factors_needed_neither_alone_suffices():
    assert not _gate().decide(**_good(confidence=0.99, burst_ms=100)).accepted
    assert not _gate().decide(**_good(confidence=0.30, burst_ms=520)).accepted
    assert _gate().decide(**_good()).accepted


def test_missing_signals_are_honest_not_invented():
    d = _gate().decide(transcript="hey dot", confidence=None, burst_ms=None)
    assert not d.accepted and d.reason in ("low_confidence", "burst_missing")


# --- presence gate interface --------------------------------------------

class _Presence:
    def __init__(self, present):
        self._present = present

    def check(self):
        return PresenceSignal(present=self._present, source="fixture")


def test_presence_absent_blocks_wake():
    d = _gate(presence=_Presence(False)).decide(**_good())
    assert not d.accepted and d.reason == "presence_absent"


def test_presence_unknown_passes_but_is_flagged():
    d = _gate(presence=_Presence(None)).decide(**_good())
    assert d.accepted and "presence_unknown" in d.flags


def test_no_presence_gate_is_flagged_not_faked():
    d = _gate().decide(**_good())
    assert d.accepted and "presence_unknown" in d.flags


# --- visual VAD: lip-motion confirm / deny interface --------------------

class _Visual:
    def __init__(self, verdict):
        self._verdict = verdict

    def confirm(self, window_ms):
        return VisualSignal(verdict=self._verdict, source="fixture",
                            lip_motion=0.8 if self._verdict == "confirm" else 0.0)


def test_visual_deny_blocks_tv_voice():
    d = _gate(visual=_Visual("deny")).decide(**_good())
    assert not d.accepted and d.reason == "visual_deny"


def test_visual_confirm_accepts_and_flags_mode():
    d = _gate(visual=_Visual("confirm")).decide(**_good())
    assert d.accepted and d.mode == "voice+vision"


def test_no_visual_signal_is_honest_voice_only():
    for visual in (None, _Visual("unavailable")):
        d = _gate(visual=visual).decide(**_good())
        assert d.accepted and d.mode == "voice-only"
        assert "visual_unavailable" in d.flags


def test_lip_motion_fixture_scores_moving_above_still():
    still = [(0.50, 0.52)] * 30                      # mouth shut, no motion
    talking = [(0.50, 0.52 + 0.06 * (i % 2)) for i in range(30)]
    assert lip_motion_score(still) < wake_v2.LIP_MOTION_THRESHOLD
    assert lip_motion_score(talking) >= wake_v2.LIP_MOTION_THRESHOLD
    assert lip_motion_score([]) == 0.0


# --- camera default: ON only when the privacy suite passes --------------

def test_camera_default_off_until_privacy_suite_passes():
    assert camera_default_on(privacy_suite_passed=False) is False
    assert camera_default_on(privacy_suite_passed=True) is True


def test_privacy_suite_needs_every_check():
    full = {name: True for name in wake_v2.PRIVACY_CHECKS}
    assert evaluate_privacy_suite(full) is True
    for name in wake_v2.PRIVACY_CHECKS:
        broken = dict(full, **{name: False})
        assert evaluate_privacy_suite(broken) is False, name
    assert evaluate_privacy_suite({}) is False


# --- 30-minute soak fixture (synthetic, no download) --------------------

def test_soak_fixture_30min_zero_false_wakes():
    m = run_soak_fixture()
    assert m["duration_s"] == 1800
    assert m["false_wakes"] == 0, m
    assert m["true_wakes_accepted"] == m["true_wakes_total"], m
    assert m["false_wakes_per_hour"] == 0.0
    # The soak must actually contain the traps, not an empty room.
    assert m["hey_dog_events"] >= 10
    assert m["bare_dot_events"] >= 10
    assert m["tv_speech_events"] >= 10
