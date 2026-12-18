"""V4 lane — affect + style router (Teji GO 2026-12-18 15:56 EST,
VOICE+VISION pack v1.2).

Prosody (pitch/energy/rate/pause) -> neutral/happy/stressed/serious/
tired heuristic; camera face signal sirf interface (MediaPipe download
bina GO nahi); dono agree tabhi subtle style shift; serious topic par
humor/filler OFF override; Dot kabhi "tum dukhi ho" nahi kahega.
Fixture SYNTHETIC hai — real-voice accuracy measured NAHI, label honest.
"""

import json
import math
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import voice_affect as va

FIXTURE = json.loads(
    (Path(__file__).parent / "voice_fixtures" / "affect_spotcheck.json")
    .read_text(encoding="utf-8"))
BASE = va.ProsodyBaseline(**FIXTURE["baseline"])


def sig(**kw):
    d = {"pitch_hz": 140.0, "pitch_range_st": 4.0, "energy_rms": 0.08,
         "rate_wpm": 150.0, "pause_ratio": 0.18}
    d.update(kw)
    return va.ProsodySignals(**d)


HAPPY = sig(pitch_hz=185, pitch_range_st=8.0, energy_rms=0.14,
            rate_wpm=175, pause_ratio=0.10)
STRESSED = sig(pitch_hz=190, pitch_range_st=2.5, energy_rms=0.16,
               rate_wpm=205, pause_ratio=0.05)
TIRED = sig(pitch_hz=116, pitch_range_st=2.5, energy_rms=0.035,
            rate_wpm=102, pause_ratio=0.42)


# --- heuristic classes ---------------------------------------------------

@pytest.mark.parametrize("case", FIXTURE["cases"],
                         ids=[c["id"] for c in FIXTURE["cases"]])
def test_spotcheck_fixture(case):
    s = va.ProsodySignals(
        pitch_hz=case["pitch_hz"], pitch_range_st=case["pitch_range_st"],
        energy_rms=case["energy_rms"], rate_wpm=case["rate_wpm"],
        pause_ratio=case["pause_ratio"])
    assert va.classify_prosody(s, BASE).affect == case["expected"]


def test_spotcheck_accuracy_honest_label():
    report = va.spot_check(FIXTURE["cases"], BASE)
    assert report["total"] == 25
    assert report["accuracy"] >= 0.8
    # Honest: synthetic hai, real accuracy ka dawa kabhi nahi.
    assert "synthetic" in report["label"].lower()
    assert "not" in report["label"].lower()
    assert "synthetic" in va.ACCURACY_LABEL.lower()


def test_neutral_when_signals_missing_or_flat():
    assert va.classify_prosody(sig(), BASE).affect == "neutral"
    empty = va.ProsodySignals(pitch_hz=0, pitch_range_st=0, energy_rms=0,
                              rate_wpm=0, pause_ratio=0)
    r = va.classify_prosody(empty, BASE)
    assert r.affect == "neutral" and r.confidence == 0.0


def test_confidence_bounded():
    for s in (HAPPY, STRESSED, TIRED, sig()):
        r = va.classify_prosody(s, BASE)
        assert 0.0 <= r.confidence <= 1.0
        assert r.affect in va.AFFECTS


# --- prosody extraction from PCM -----------------------------------------

def _pcm(freq, seconds=1.0, rate=16000, amp=0.3, silence_tail=0.0):
    n = int(rate * seconds)
    frames = [int(32767 * amp * math.sin(2 * math.pi * freq * i / rate))
              for i in range(n)]
    frames += [0] * int(rate * silence_tail)
    return struct.pack(f"<{len(frames)}h", *frames)


def test_extract_prosody_pitch_energy_pause_rate():
    pcm = _pcm(180, seconds=1.0, silence_tail=0.5)
    s = va.extract_prosody(pcm, 16000, transcript="ek do teen chaar paanch chhe")
    assert s.pitch_hz == pytest.approx(180, abs=15)
    assert s.energy_rms > 0.1
    assert s.pause_ratio == pytest.approx(0.33, abs=0.12)
    assert s.rate_wpm == pytest.approx(6 / 1.5 * 60, abs=30)


def test_extract_prosody_silence_is_neutral_safe():
    s = va.extract_prosody(b"\x00\x00" * 16000, 16000, transcript="")
    assert va.classify_prosody(s, BASE).affect == "neutral"


# --- face interface: no download, unavailable honest ---------------------

def test_face_provider_unavailable_without_download():
    p = va.UnavailableFaceProvider()
    assert p.sample() is None
    assert "mediapipe" in p.unavailable_reason.lower()
    # Download sirf list hai — module import par kuch download nahi hota.
    assert va.DOWNLOADS_NEEDED
    assert all("mediapipe" in d["name"].lower() or
               "face" in d["name"].lower() for d in va.DOWNLOADS_NEEDED)
    assert all(d["size_mb"] > 0 for d in va.DOWNLOADS_NEEDED)


# --- fusion: dono agree tabhi shift --------------------------------------

def face(affect, conf=0.8):
    return va.FaceAffectSignal(affect=affect, confidence=conf)


def test_no_face_signal_no_shift():
    d = va.route_style(HAPPY, face=None, baseline=BASE)
    assert d.shift_applied is False
    assert d.style == "neutral"
    assert d.voice_affect == "happy"  # pehchana, par shift nahi


def test_disagreement_no_shift():
    d = va.route_style(HAPPY, face=face("tired"), baseline=BASE)
    assert d.shift_applied is False and d.style == "neutral"


def test_low_confidence_face_no_shift():
    d = va.route_style(HAPPY, face=face("happy", 0.3), baseline=BASE)
    assert d.shift_applied is False


def test_agreement_subtle_shift_only():
    d = va.route_style(HAPPY, face=face("happy"), baseline=BASE)
    assert d.shift_applied is True and d.style == "happy"
    # Subtle mirror: had se zyada kabhi nahi.
    assert abs(d.warmth_delta) <= 0.15
    assert 0.92 <= d.pace_factor <= 1.05
    assert d.humor_level <= 0.5


def test_agreed_stressed_calms_not_mirrors_up():
    d = va.route_style(STRESSED, face=face("stressed"), baseline=BASE)
    assert d.shift_applied is True
    assert d.pace_factor < 1.0          # dheere, tez mirror nahi
    assert d.humor_level == 0.0
    assert d.filler_allowed is False


def test_agreed_tired_gentle_short():
    d = va.route_style(TIRED, face=face("tired"), baseline=BASE)
    assert d.shift_applied is True
    assert d.brevity == "short"
    assert d.humor_level <= 0.1


# --- serious-topic override ----------------------------------------------

@pytest.mark.parametrize("text", [
    "bank ka karz kaise chukau, notice aa gaya",
    "hospital me report kharab aayi hai",
    "court ki date kal hai, police bhi aayi thi",
    "accident ho gaya, chot lagi hai",
    "my father passed away yesterday",
    "paise khatm ho gaye, rent nahi de paya",
])
def test_serious_topic_detected(text):
    assert va.is_serious_topic(text) is True


def test_casual_topic_not_serious():
    assert va.is_serious_topic("aaj cricket match kab hai") is False
    assert va.is_serious_topic("") is False


def test_serious_topic_overrides_happy_agreement():
    d = va.route_style(HAPPY, face=face("happy"), baseline=BASE,
                       topic_text="hospital ki report aa gayi hai")
    assert d.serious_override is True
    assert d.humor_level == 0.0
    assert d.filler_allowed is False
    assert d.style == "serious_calm"


def test_serious_flag_explicit():
    d = va.route_style(HAPPY, face=face("happy"), baseline=BASE,
                       serious_topic=True)
    assert d.serious_override is True and d.humor_level == 0.0


# --- kabhi "tum dukhi ho" nahi -------------------------------------------

@pytest.mark.parametrize("text", [
    "Tum dukhi ho, kya hua?",
    "aap thake hue lag rahe ho",
    "You sound stressed today.",
    "lagta hai tum pareshan ho",
    "You seem sad.",
])
def test_forbidden_affect_claim_detected(text):
    assert va.contains_forbidden_affect_claim(text) is True


@pytest.mark.parametrize("text", [
    "Theek hai, main abhi check karta hu.",
    "Ye kaam mushkil hai, step by step karte hain.",
    "Report aa gayi, pehle numbers dekhte hain.",
])
def test_normal_reply_not_flagged(text):
    assert va.contains_forbidden_affect_claim(text) is False


def test_addendum_never_names_user_emotion():
    for s, f in [(HAPPY, face("happy")), (STRESSED, face("stressed")),
                 (TIRED, face("tired")), (sig(), None)]:
        d = va.route_style(s, face=f, baseline=BASE)
        line = va.style_addendum(d)
        assert not va.contains_forbidden_affect_claim(line)
        assert "never" in line.lower()  # emotion naam lene ki manahi saaf


def test_addendum_serious_says_no_humor_no_filler():
    d = va.route_style(HAPPY, face=face("happy"), baseline=BASE,
                       serious_topic=True)
    line = va.style_addendum(d).lower()
    assert "no humor" in line and "no filler" in line


# --- V4 live_voice hookup (chain link) -------------------------------------

def _session():
    from ora_dot import live_voice as lv
    return lv.LiveVoiceSession(lv.UnavailableSTT(), lv.UnavailableTTS())


def test_hookup_no_face_provider_neutral_style():
    s = _session()
    line = s.voice_addendum("aaj cricket match kab hai")
    assert "usual warm" in line
    assert s.last_style_decision["style"] == "neutral"
    assert s.last_style_decision["shift_applied"] is False


def test_hookup_serious_topic_override_without_face():
    s = _session()
    line = s.voice_addendum("hospital ki report aa gayi hai")
    assert "no humor" in line.lower()
    assert s.last_style_decision["serious_override"] is True
    assert s.status()["style"]["style"] == "serious_calm"


def test_hookup_face_provider_attached_but_unavailable_neutral():
    s = _session()
    s.attach_face_provider(va.UnavailableFaceProvider())
    s.note_utterance_audio(b"\x00\x00" * 16000)
    line = s.voice_addendum("hello dot")
    assert s.last_style_decision["style"] == "neutral"
    assert not va.contains_forbidden_affect_claim(line)


def test_hookup_broken_face_provider_never_crashes():
    class Boom:
        def sample(self):
            raise RuntimeError("camera fail")
    s = _session()
    s.attach_face_provider(Boom())
    line = s.voice_addendum("hello")
    assert s.last_style_decision["style"] == "neutral"
    assert line
