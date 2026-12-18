"""VOICE V3 STT quality (Teji 2026-12-18 15:56, pack v1.2).

Vocab bias (names/projects/Hinglish), confidence repair wire
(low confidence guess banned — "ek baar aur bolo"), 50-line
Hinglish WER/intent harness, weak-voice lines, NC-on fixture
interface. Fake model only — no download, no mic. Synthetic
numbers are labelled synthetic; real-voice WER is G7, later.
"""

import json
import math
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import local_voice, stt_quality

FIXTURE = (Path(__file__).parent / "voice_fixtures"
           / "stt_hinglish_corpus_v3.json")


def _pcm(seconds, amp=0.3, freq=220):
    n = int(16000 * seconds)
    return b"".join(
        struct.pack("<h", int(32767 * amp * math.sin(
            2 * math.pi * freq * i / 16000)))
        for i in range(n))


class FakeModel:
    def __init__(self, detects, transcripts):
        self.detects = list(detects)
        self.transcripts = transcripts  # lang -> (text, logprob, extra)
        self.calls = []

    def detect_language(self, audio):
        return self.detects.pop(0)

    def transcribe(self, audio, language=None, initial_prompt=None,
                   **kw):
        self.calls.append({"language": language,
                           "initial_prompt": initial_prompt, **kw})
        text, logprob, extra = self.transcripts[language]
        seg = SimpleNamespace(text=" " + text, start=0.0, end=1.0,
                              avg_logprob=logprob, **extra)
        info = SimpleNamespace(language=language,
                               language_probability=0.9)
        return [seg], info


def _engine(model):
    eng = local_voice.FasterWhisperEngine(device="cpu")
    eng._model = model
    return eng


# --- vocab bias ----------------------------------------------------

def test_bias_names_projects_hinglish_present():
    bias = stt_quality.build_bias("hi")
    for term in ("Tejinder", "Teji", "Gurnaman", "Brampton",
                 "Aurem", "ORA", "Dot", "Aurem Loop",
                 "Aurem Deploy", "Sentinel", "Jarvis",
                 "karo", "batao", "bhejo", "kholo"):
        assert term in bias["prompt"], term
        assert term in bias["hotwords"], term


def test_bias_extra_vocab_first_deduped_capped():
    bias = stt_quality.build_bias(
        None, extra_vocab=["MyProject", "teji", "MyProject", "  "])
    assert bias["terms"][0] == "MyProject"
    lowered = [t.lower() for t in bias["terms"]]
    assert len(lowered) == len(set(lowered))
    assert len(bias["terms"]) <= stt_quality.MAX_BIAS_TERMS


def test_engine_passes_hotwords_and_prompt():
    model = FakeModel(
        detects=[("hi", 0.92, [("hi", 0.92), ("en", 0.05)])],
        transcripts={"hi": ("Dot report kholo", -0.2,
                            {"no_speech_prob": 0.01,
                             "compression_ratio": 1.2})})
    out = _engine(model).transcribe(_pcm(1.0), None)
    assert out["text"] == "Dot report kholo"
    call = model.calls[0]
    assert "Aurem Loop" in call["initial_prompt"]
    assert "Tejinder" in call["hotwords"]


# --- confidence repair: guess banned -------------------------------

def test_confident_detect_weak_logprob_still_repair():
    # #365 gap: detect 0.95 + avg_logprob -1.6 fed the guess.
    model = FakeModel(
        detects=[("hi", 0.95, [("hi", 0.95), ("en", 0.03)])],
        transcripts={"hi": ("galat guess words", -1.6,
                            {"no_speech_prob": 0.01,
                             "compression_ratio": 1.2})})
    out = _engine(model).transcribe(_pcm(1.0), None)
    assert out["repair_needed"] is True
    assert out["text"] == ""
    assert "again" in out["repair_prompt"].lower()


def test_no_speech_and_compression_hallucination_repair():
    for extra in ({"no_speech_prob": 0.9, "compression_ratio": 1.2},
                  {"no_speech_prob": 0.01, "compression_ratio": 3.1}):
        model = FakeModel(
            detects=[("en", 0.95, [("en", 0.95), ("hi", 0.03)])],
            transcripts={"en": ("thank you thank you", -0.3, extra)})
        out = _engine(model).transcribe(_pcm(1.0), None)
        assert out["repair_needed"] is True, extra
        assert out["text"] == ""


def test_good_confidence_accepted_with_confidence_fields():
    model = FakeModel(
        detects=[("hi", 0.9, [("hi", 0.9), ("en", 0.08)])],
        transcripts={"hi": ("report kholo", -0.25,
                            {"no_speech_prob": 0.02,
                             "compression_ratio": 1.1})})
    out = _engine(model).transcribe(_pcm(1.0), None)
    assert out["repair_needed"] is False
    assert out["confidence"]["avg_logprob"] == -0.25
    assert out["confidence"]["detect_prob"] == 0.9


def test_verdict_unit_rules():
    v = stt_quality.confidence_verdict
    assert v(0.9, -0.2, text="report kholo")["accept"] is True
    assert v(0.9, -1.6, text="guess")["repair_needed"] is True
    assert v(0.9, -0.2, text="")["repair_needed"] is True
    assert v(0.3, -0.8, text="guess")["repair_needed"] is True
    assert v(0.9, -0.2, no_speech_prob=0.9,
             text="x")["repair_needed"] is True


# --- weak voice ------------------------------------------------------

def test_weak_voice_measured_and_normalized_silence_untouched():
    weak = _pcm(1.0, amp=0.01)          # ~ -43 dBFS RMS sine
    assert stt_quality.is_weak_voice(weak) is True
    _fixed, info = stt_quality.normalize_weak_pcm(weak)
    assert info["applied"] is True
    assert info["rms_dbfs_after"] > info["rms_dbfs_before"] + 10
    assert info["peak_dbfs_after"] <= -0.9
    silence = b"\x00\x00" * 16000
    same, info2 = stt_quality.normalize_weak_pcm(silence)
    assert same == silence and info2["applied"] is False
    loud = _pcm(1.0, amp=0.3)
    same3, info3 = stt_quality.normalize_weak_pcm(loud)
    assert same3 == loud and info3["applied"] is False


def test_engine_normalizes_weak_voice_before_stt():
    seen = {}

    class LevelModel(FakeModel):
        def detect_language(self, audio):
            seen["peak"] = max(abs(v) for v in audio)
            return super().detect_language(audio)

    model = LevelModel(
        detects=[("hi", 0.9, [("hi", 0.9), ("en", 0.08)])],
        transcripts={"hi": ("report kholo", -0.2,
                            {"no_speech_prob": 0.01,
                             "compression_ratio": 1.2})})
    out = _engine(model).transcribe(_pcm(1.0, amp=0.01), None)
    assert out["text"] == "report kholo"
    assert seen["peak"] > 0.1           # was 0.01 before the fix
    assert out["weak_voice"]["applied"] is True


# --- corpus + WER/intent harness -------------------------------------

def test_corpus_50_hinglish_intents_weak_and_nc_conditions():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    lines = data["lines"]
    assert len(lines) == 50
    assert all(r["language"] == "hi-en" for r in lines)
    assert all(r["intent"] for r in lines)
    assert sum(1 for r in lines if r.get("weak_voice")) >= 8
    for r in lines:
        assert {"clean", "weak", "nc_on", "nc_off"} <= set(
            r["conditions"])
        assert r["audio_ref"] is None   # G7 recording, not faked
    assert data["synthetic"] is True
    assert "G7" in data["note"]


def test_wer_and_intent_scoring_synthetic_labelled():
    assert stt_quality.word_error_rate(
        "Dot report kholo", "dot report kholo") == 0.0
    assert stt_quality.word_error_rate(
        "Dot report kholo please", "Dot report kholo") == 0.25
    assert stt_quality.intent_of("Chrome band karo") == "close"
    assert stt_quality.intent_of("report kholo please") == "open"
    assert stt_quality.intent_of("Gurnaman ko message bhejo") == \
        "message"
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    hyps = {r["id"]: {"text": r["text"], "language": "hi",
                      "condition": "nc_on"}
            for r in data["lines"]}
    score = stt_quality.score_hypotheses(data["lines"], hyps)
    assert score["n"] == 50
    assert score["wer"] == 0.0
    assert score["intent_accuracy"] == 1.0
    assert score["synthetic"] is True
    assert score["by_condition"]["nc_on"]["n"] == 50


def test_nc_fixture_interface_runs_injected_fn_per_condition():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    lines = data["lines"][:3]
    seen = []

    def fake_transcribe(line, condition):
        seen.append((line["id"], condition))
        return {"text": line["text"], "language": "hi"}

    out = stt_quality.run_fixture(
        lines, fake_transcribe, conditions=["nc_on", "nc_off"])
    assert len(seen) == 6
    assert out["by_condition"]["nc_on"]["wer"] == 0.0
    assert out["by_condition"]["nc_off"]["wer"] == 0.0
    # No audio recorded yet -> numbers must say synthetic.
    assert out["synthetic"] is True
    assert "G7" in out["note"]


# --- model upgrade list: no download ---------------------------------

def test_model_upgrade_list_sizes_license_no_download():
    rows = {r["model"]: r for r in stt_quality.MODEL_UPGRADES}
    assert {"medium", "large-v3"} <= set(rows)
    for row in rows.values():
        assert row["approx_download_gb"] > 0
        assert row["license"] == "MIT"
        assert row["downloaded"] is False
        assert row["needs_teji_go"] is True
    assert rows["large-v3"]["approx_download_gb"] > \
        rows["medium"]["approx_download_gb"]
    # Engine default stays small until Teji GO.
    assert local_voice.STT_MODEL == "small"


# --- API repair wire ---------------------------------------------------

def test_api_repair_guess_never_returned_as_text(tmp_path):
    from typing import ClassVar

    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.config import Settings
    from ora_dot.database import Database
    from ora_dot.main import create_app
    from ora_dot.voice import constant_frame

    class RepairStt:
        describe: ClassVar[dict] = {"engine": "fake-stt",
                                    "installed": True,
                                    "local_only": True}

        def transcribe(self, pcm, language):
            return {"text": "", "language": None, "languages": [],
                    "repair_needed": True,
                    "repair_reason": "low_logprob",
                    "repair_prompt": stt_quality.REPAIR_PROMPT,
                    "confidence": {"detect_prob": 0.95,
                                   "avg_logprob": -1.6},
                    "weak_voice": {"applied": False}}

    class FakeTts:
        describe: ClassVar[dict] = {"engine": "fake-tts",
                                    "installed": True,
                                    "local_only": True}

        def synthesize(self, text, voice_id):
            return local_voice.pcm16_to_wav(b"\x00\x00" * 1600)

    registry = local_voice.EngineRegistry(
        tmp_path, stt=RepairStt(), tts=FakeTts())
    local_voice._REGISTRIES[str(tmp_path)] = registry
    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    client = TestClient(app)
    r = client.post("/api/voice/transcribe",
                    content=constant_frame(0.3) * 50,
                    headers={"Content-Type": "audio/x-pcm16"})
    body = r.json()
    assert body["ok"] is False
    assert body["text"] == ""
    assert body["repair_needed"] is True
    assert body["repair_reason"] == "low_logprob"
    assert "again" in body["error"].lower()
    assert body["retryable"] is True
