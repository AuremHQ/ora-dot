"""Lane 5 — two-stage energy-gated barge-in (voice.py).

Tests the fallback design from the Nov 23 voice V1 interrupt
report: stage 1 fast energy gate stops Dot at once, stage 2
KWS/ASR confirm on the buffered clean audio decides listen vs
resume. All audio here is synthetic PCM (constant-amplitude
frames) — no mic, no model, no network. The live-mic acceptance
demo with Teji at the mic stays owed.
"""

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.voice import (  # noqa: E402
    BargeInController,
    EnergyGate,
    NullDetector,
    constant_frame,
    measure_barge_in_latency,
    pcm16_rms,
)

ECHO_REF = 0.2   # playback reference RMS while Dot speaks
ECHO_IN_MIC = ECHO_REF * 0.0388  # what the mic hears of Dot (~-28 dB)
LOUD = 0.3      # a human interrupting, well above the echo estimate


def _frames(rms, n):
    return [constant_frame(rms) for _ in range(n)]


def _feed(controller, frames, echo_rms=ECHO_REF):
    events = []
    for f in frames:
        e = controller.feed_mic(f, echo_rms)
        if e is not None:
            events.append(e)
    return events


# --- PCM helpers ------------------------------------------------------------

def test_pcm16_rms_of_silence_is_zero():
    assert pcm16_rms(b"\x00\x00" * 320) == 0.0
    assert pcm16_rms(b"") == 0.0


def test_pcm16_rms_of_constant_frame_matches_amplitude():
    assert abs(pcm16_rms(constant_frame(0.5)) - 0.5) < 0.002


def test_constant_frame_has_expected_length():
    assert len(constant_frame(0.1)) == 320 * 2  # 20 ms @ 16 kHz, 16-bit


# --- stage 1: energy gate triggers ------------------------------------------

def test_gate_trips_on_loud_mic_over_echo():
    gate = EnergyGate()
    # Two consecutive loud frames trip (consecutive=2 by default).
    assert gate.feed(constant_frame(LOUD), ECHO_REF) is False
    assert gate.feed(constant_frame(LOUD), ECHO_REF) is True
    assert gate.trips == 1


def test_gate_trips_faster_with_single_frame_setting():
    gate = EnergyGate(consecutive=1)
    assert gate.feed(constant_frame(LOUD), ECHO_REF) is True


def test_gate_ignores_dot_only_speech():
    """Mic hearing exactly Dot's echo must never trip — this is the
    self-conversation false-turn case (spike: 8-37 false turns / 5
    min with VAD). 200 frames = 4 s of Dot talking alone."""
    gate = EnergyGate()
    for f in _frames(ECHO_IN_MIC, 200):
        assert gate.feed(f, ECHO_REF) is False
    assert gate.trips == 0


def test_gate_ignores_dot_speech_even_just_below_margin():
    """Mic at echo estimate x 1.9 (just under the +6 dB ~2x margin)
    must not trip; x 2.1 must trip. The margin is a real boundary,
    not a guess."""
    gate = EnergyGate()
    below = ECHO_IN_MIC * 1.9
    for f in _frames(below, 10):
        assert gate.feed(f, ECHO_REF) is False
    gate2 = EnergyGate()
    above = ECHO_IN_MIC * 2.1
    assert gate2.feed(constant_frame(above), ECHO_REF) is False
    assert gate2.feed(constant_frame(above), ECHO_REF) is True


def test_gate_ignores_silence_and_room_noise():
    gate = EnergyGate()
    for rms in (0.0, 0.001, 0.004):
        for f in _frames(rms, 20):
            assert gate.feed(f, ECHO_REF) is False
    assert gate.trips == 0


def test_gate_ignores_single_frame_click():
    """One loud frame (a click/clap) must not stop Dot — the
    consecutive-frames rule exists for exactly this."""
    gate = EnergyGate()
    assert gate.feed(constant_frame(LOUD), ECHO_REF) is False
    assert gate.feed(constant_frame(0.0), ECHO_REF) is False
    assert gate.feed(constant_frame(LOUD), ECHO_REF) is False
    assert gate.trips == 0


def test_gate_trips_when_dot_is_quiet_but_mic_is_loud():
    """Echo reference 0 (Dot between words): any mic sound above
    the noise floor trips — correct, there is no echo to confuse
    it with."""
    gate = EnergyGate()
    assert gate.feed(constant_frame(LOUD), 0.0) is False
    assert gate.feed(constant_frame(LOUD), 0.0) is True


def test_gate_threshold_matches_6db_margin():
    gate = EnergyGate()
    expected = ECHO_IN_MIC * (10.0 ** (6.0 / 20.0))
    assert abs(gate.threshold_for(ECHO_REF) - expected) < 1e-9


# --- stage 1+2: controller fallback path ------------------------------------

def test_controller_stops_on_trip_and_buffers_for_confirm():
    calls = []
    ctl = BargeInController(on_stop=lambda: calls.append("stop"))
    ctl.start_speaking()
    assert _feed(ctl, _frames(ECHO_IN_MIC, 5)) == []
    events = _feed(ctl, _frames(LOUD, 2))
    assert len(events) == 1
    assert events[0]["event"] == "stopped"
    assert ctl.state == "confirming"
    assert calls == ["stop"]
    assert ctl.stops == 1
    # While confirming, further mic frames are buffered, not gated.
    assert _feed(ctl, _frames(LOUD, 5)) == []
    assert ctl.stops == 1


def test_controller_confirmed_interrupt_stays_listening():
    confirmed = []

    class FakeKws:
        def detect(self, audio, sample_rate):
            assert len(audio) > 0, "confirm must receive buffered audio"
            assert sample_rate == 16000
            return True

    ctl = BargeInController(on_confirmed=lambda: confirmed.append(1))
    ctl.start_speaking()
    _feed(ctl, _frames(LOUD, 2))
    assert ctl.state == "confirming"
    _feed(ctl, _frames(0.05, 3))  # the interrupt word, Dot now silent
    result = ctl.confirm(FakeKws())
    assert result["confirmed"] is True
    assert ctl.state == "listening"
    assert confirmed == [1]
    assert ctl.confirmed == 1


def test_controller_false_stop_resumes_dot():
    """A loud cough stops Dot (stage 1), stage 2 finds no keyword,
    Dot resumes. The false stop costs a pause, not a lost reply."""
    resumed = []

    class FakeKws:
        def detect(self, audio, sample_rate):
            return False

    ctl = BargeInController(on_resume=lambda: resumed.append(1))
    ctl.start_speaking()
    _feed(ctl, _frames(LOUD, 2))
    assert ctl.state == "confirming"
    result = ctl.confirm(FakeKws())
    assert result["confirmed"] is False
    assert result["reason"] == "no_keyword"
    assert ctl.state == "speaking"
    assert resumed == [1]
    assert ctl.resumed == 1
    # And the gate works again after the resume.
    events = _feed(ctl, _frames(LOUD, 2))
    assert len(events) == 1
    assert ctl.stops == 2


def test_controller_no_detector_resumes_safely():
    """With no KWS plugged in (NullDetector / None), a stop
    resumes Dot instead of hanging in confirming forever."""
    ctl = BargeInController()
    ctl.start_speaking()
    _feed(ctl, _frames(LOUD, 2))
    assert ctl.confirm(NullDetector())["confirmed"] is False
    assert ctl.state == "speaking"
    ctl.start_speaking()
    _feed(ctl, _frames(LOUD, 2))
    assert ctl.confirm(None)["confirmed"] is False
    assert ctl.state == "speaking"


def test_controller_does_not_trip_when_idle():
    """Gate is live only while Dot speaks. Loud mic while idle
    (user talking before Dot answers) must not fire on_stop."""
    calls = []
    ctl = BargeInController(on_stop=lambda: calls.append("stop"))
    assert _feed(ctl, _frames(LOUD, 5)) == []
    assert calls == []
    ctl.start_speaking()
    ctl.finish_speaking()
    assert _feed(ctl, _frames(LOUD, 5)) == []
    assert calls == []


def test_controller_confirm_outside_confirming_is_noop():
    ctl = BargeInController()
    assert ctl.confirm() == {"confirmed": False,
                             "reason": "not_confirming", "state": "idle"}
    ctl.start_speaking()
    assert ctl.confirm()["reason"] == "not_confirming"


def test_controller_callback_error_never_breaks_the_loop():
    """A raising on_stop hook is counted, not fatal — the audio
    loop must keep running even if a hook is broken."""
    def _bad():
        raise RuntimeError("hook broke")

    ctl = BargeInController(on_stop=_bad)
    ctl.start_speaking()
    events = _feed(ctl, _frames(LOUD, 2))
    assert len(events) == 1
    assert ctl.state == "confirming"
    assert ctl.callback_errors == 1


def test_controller_status_counts():
    ctl = BargeInController()
    ctl.start_speaking()
    _feed(ctl, _frames(LOUD, 2))
    ctl.confirm(NullDetector())
    status = ctl.status()
    assert status == {
        "state": "speaking", "stops": 1, "confirmed": 0, "resumed": 1,
        "callback_errors": 0, "frames_seen": 2, "gate_trips": 1,
    }


# --- latency measurement harness --------------------------------------------

def test_latency_harness_reports_real_numbers():
    """The headline measurement: onset -> stop issued, on
    synthetic audio, with the method stated in the result. The
    decision must be well inside the old 200 ms target — the gate
    fires on energy onset, not after a ~700 ms word ends."""
    result = measure_barge_in_latency(reps=20)
    d = result.as_dict()
    print(f"\nBarge-in latency (synthetic, 20 reps): "
          f"decision_audio={d['decision_audio_ms']:.0f}ms "
          f"stop_callback_wall median={d['median_wall_ms']:.3f}ms "
          f"p95={d['p95_wall_ms']:.3f}ms "
          f"onset_to_stop={d['onset_to_stop_ms']:.3f}ms")
    # 2 consecutive 20 ms frames = 40 ms of audio before the trip.
    assert result.frames_to_trip == 2
    assert result.decision_audio_ms == 40.0
    assert result.onset_to_stop_ms < 200, d
    assert result.median_wall_ms < 100, d
    assert result.p95_wall_ms < 100, d
    assert d["target_met_decision_only"] is True
    # The result is honest about what it does NOT cover.
    assert "Physical silence" in d["note"]
    assert "live-mic" in d["note"]


def test_latency_harness_single_frame_setting_is_faster():
    result = measure_barge_in_latency(
        gate=EnergyGate(consecutive=1), reps=5)
    assert result.frames_to_trip == 1
    assert result.decision_audio_ms == 20.0
    assert result.onset_to_stop_ms < 200

