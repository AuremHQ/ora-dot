"""STT 1.3b language auto-detect (Teji 2026-12-18 15:41).

Pinned language is banned: every utterance auto-picks, segment-wise
for code-switching, region vocab bias, low confidence -> repair,
never a guess. Fake whisper model only — no download, no mic.
"""

import json
import math
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import local_voice

FIXTURE = (Path(__file__).parent / "voice_fixtures"
           / "stt_autolang_corpus.json")


def _pcm(seconds, amp=0.3, freq=220):
    n = int(16000 * seconds)
    return b"".join(
        struct.pack("<h", int(32767 * amp * math.sin(
            2 * math.pi * freq * i / 16000)))
        for i in range(n))


def _silence(seconds):
    return b"\x00\x00" * int(16000 * seconds)


class FakeModel:
    """faster-whisper stand-in: detect_language + transcribe."""

    def __init__(self, detects, transcripts):
        self.detects = list(detects)          # [(lang, prob, [(l,p)..])]
        self.transcripts = transcripts        # lang -> (text, logprob)
        self.calls = []

    def detect_language(self, audio):
        return self.detects.pop(0)

    def transcribe(self, audio, language=None, initial_prompt=None,
                   **kw):
        self.calls.append({"language": language,
                           "initial_prompt": initial_prompt, **kw})
        text, logprob = self.transcripts[language]
        seg = SimpleNamespace(text=" " + text, start=0.0, end=1.0,
                              avg_logprob=logprob, no_speech_prob=0.01)
        info = SimpleNamespace(language=language,
                               language_probability=0.9)
        return [seg], info


def _engine(model):
    eng = local_voice.FasterWhisperEngine(device="cpu")
    eng._model = model
    return eng


def test_pinned_language_banned_always_auto():
    for asr in ("en-IN", "en-US", "hi-IN", "pa-IN"):
        for reply in ("en", "hi", "hinglish"):
            assert local_voice.resolve_stt_language(asr, reply) is None


def test_region_vocab_bias_names_present():
    prompt = local_voice.stt_bias_prompt("hi")
    for name in ("Tejinder", "Gurnaman", "Brampton", "Aurem",
                 "ORA", "Dot"):
        assert name in prompt


def test_two_pass_detect_then_transcribe_with_bias():
    model = FakeModel(
        detects=[("hi", 0.92, [("hi", 0.92), ("en", 0.05)])],
        transcripts={"hi": ("Tejinder Brampton gaya", -0.2)})
    out = _engine(model).transcribe(_pcm(1.0), "en")  # pin ignored
    assert out["text"] == "Tejinder Brampton gaya"
    assert out["language"] == "hi"
    assert model.calls[0]["language"] == "hi"
    assert "Tejinder" in model.calls[0]["initial_prompt"]
    assert out["repair_needed"] is False


def test_code_switch_segment_wise_languages():
    audio = _pcm(1.0) + _silence(0.6) + _pcm(1.0, freq=330)
    model = FakeModel(
        detects=[("hi", 0.9, [("hi", 0.9), ("en", 0.08)]),
                 ("en", 0.88, [("en", 0.88), ("hi", 0.1)])],
        transcripts={"hi": ("chrome band karo", -0.2),
                     "en": ("open the report", -0.2)})
    out = _engine(model).transcribe(audio, None)
    assert out["languages"] == ["hi", "en"]
    assert "chrome band karo" in out["text"]
    assert "open the report" in out["text"]
    assert [c["language"] for c in model.calls] == ["hi", "en"]


def test_low_detect_confidence_top2_by_stt_confidence():
    model = FakeModel(
        detects=[("pa", 0.42, [("pa", 0.42), ("hi", 0.40)])],
        transcripts={"pa": ("galat words", -1.4),
                     "hi": ("sahi words Tejinder", -0.15)})
    out = _engine(model).transcribe(_pcm(1.0), None)
    assert out["language"] == "hi"
    assert out["text"] == "sahi words Tejinder"
    assert {c["language"] for c in model.calls} == {"pa", "hi"}


def test_both_low_repair_not_guess():
    model = FakeModel(
        detects=[("pa", 0.35, [("pa", 0.35), ("hi", 0.33)])],
        transcripts={"pa": ("???", -2.0), "hi": ("???", -1.9)})
    out = _engine(model).transcribe(_pcm(1.0), None)
    assert out["repair_needed"] is True
    assert out["text"] == ""
    assert "language" in out["repair_prompt"].lower()


def test_live_adapter_never_pins_and_repair_raises():
    seen = {}

    class FakeEngine:
        describe: ClassVar[dict] = {"engine": "fake"}

        def transcribe(self, audio, language):
            seen["language"] = language
            return {"text": "", "language": None,
                    "repair_needed": True,
                    "repair_prompt": "Which language? Say it again."}

    adapter = local_voice.LiveSttAdapter(FakeEngine())
    try:
        adapter.transcribe(_pcm(0.5), 16000, "en-IN")
    except local_voice.VoiceError as exc:
        assert "language" in exc.reason.lower()
    else:
        raise AssertionError("repair transcript was fed to the agent")
    assert seen["language"] is None


def test_fixture_50_lines_3plus_languages_code_switch():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    lines = data["lines"]
    assert len(lines) == 50
    langs = {row["language"] for row in lines}
    assert {"en", "hi", "pa"} <= langs
    assert sum(1 for r in lines if r.get("code_switch")) >= 10
    assert data["targets"]["language_detect_accuracy"] >= 0.95
    assert data["targets"]["code_switch_wer_max"] <= 0.20
