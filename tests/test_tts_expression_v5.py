"""V5 TTS expression tests (VOICE+VISION v1.2, Teji GO 2026-12-18).

Fixture-driven, stdlib only: no Piper binary, no asset download,
no network. The fake engine proves streaming order/timing shape;
real Rohan audio timing stays a PC proof item.
"""
import itertools
import json
import math
import struct
import sys
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import tts_expression as tx
from ora_dot.local_voice import LiveTtsAdapter, PiperEngine

FIXTURE = json.loads((Path(__file__).parent / "voice_fixtures"
                      / "tts_expression_v5.json").read_text())


def _sine_pcm(dbfs=-20.0, seconds=0.5, freq=200.0, rate=16000):
    amp = 32767 * (10 ** (dbfs / 20.0))
    return b"".join(struct.pack(
        "<h", int(amp * math.sin(2 * math.pi * freq * i / rate)))
        for i in range(int(seconds * rate)))


def test_all_six_rohan_presets_speed_pitch_pause():
    assert sorted(tx.PRESETS) == sorted(FIXTURE["presets"])
    for name, p in tx.PRESETS.items():
        assert p.voice_id == "hi_IN-rohan-medium", name
        assert 0.7 <= p.speed <= 1.4, name
        assert -4.0 <= p.pitch_semitones <= 4.0, name
        assert 0.0 <= p.pause_s <= 1.0, name
        # Piper length-scale is inverse speed.
        assert abs(p.length_scale - 1.0 / p.speed) < 1e-9
    # Presets actually differ (not six copies of neutral).
    speeds = {p.speed for p in tx.PRESETS.values()}
    pitches = {p.pitch_semitones for p in tx.PRESETS.values()}
    assert len(speeds) >= 4 and len(pitches) >= 4
    assert tx.PRESETS["urgent"].speed > tx.PRESETS["empathetic"].speed
    assert tx.PRESETS["cheerful"].pitch_semitones > 0
    assert tx.PRESETS["serious"].pitch_semitones < 0


def test_emotion_detect_from_fixture_replies():
    for row in FIXTURE["replies"]:
        assert tx.detect_emotion(row["text"]) == row["emotion"], row
    assert tx.detect_emotion("hello") == "neutral-warm"
    assert tx.detect_emotion("hello", hint="urgent") == "urgent"
    assert tx.detect_emotion("hello", hint="bogus") == "neutral-warm"


def test_filler_max_one_per_reply_from_pool():
    for row in FIXTURE["replies"]:
        out = tx.add_filler(row["text"], emotion=row["emotion"], seed=7)
        assert tx.count_fillers(out) <= FIXTURE["filler_max_per_reply"]
    # Existing filler is never doubled.
    out = tx.add_filler("Hmm, ho jayega.", seed=1)
    assert tx.count_fillers(out) == 1
    # Deterministic for a seed, filler comes from the pool.
    a = tx.add_filler("Kaam ho gaya hai.", seed=3)
    assert a == tx.add_filler("Kaam ho gaya hai.", seed=3)
    assert any(f.lower() in a.lower() for f in tx.FILLER_POOL)


def test_laughter_synthesized_cc0_license_log_no_asset():
    pcm = tx.synthesize_laughter(seconds=0.6)
    assert len(pcm) == int(0.6 * 16000) * 2
    assert tx.pcm_rms_dbfs(pcm) > -40.0  # audible, not silence
    log = tx.LAUGHTER_LICENSE_LOG
    assert log["source"] == "synthesized-in-code"
    assert log["asset_download"] is False
    assert "CC0" in log["license"]
    # No audio asset files shipped in the module dir for laughter.
    mod_dir = Path(tx.__file__).parent
    assert not list(mod_dir.glob("*laugh*.wav"))
    assert not list(mod_dir.glob("*laugh*.mp3"))


def test_loudness_normalize_jump_at_most_3_lu_fixture():
    seq = FIXTURE["loudness_sequence_dbfs"]
    norm = tx.LoudnessNormalizer(target_lufs=FIXTURE["loudness"]
                                 ["target_lufs_approx"],
                                 max_jump_lu=FIXTURE["loudness"]
                                 ["max_jump_lu"])
    outs = []
    for dbfs in seq:
        pcm = norm.normalize_pcm(_sine_pcm(dbfs=dbfs))
        outs.append(tx.approx_lufs(pcm))
    for prev, cur in itertools.pairwise(outs):
        assert abs(cur - prev) <= 3.0 + 0.05, outs
    # Converges toward target instead of staying raw.
    assert abs(outs[-1] - (-16.0)) < abs(seq[-1] - (-16.0))
    # No clipping.
    loud = tx.LoudnessNormalizer().normalize_pcm(_sine_pcm(dbfs=-1.0))
    peak = max(abs(s[0]) for s in struct.iter_unpack("<h", loud))
    assert peak <= 32767


def test_duck_to_20_percent():
    bg = _sine_pcm(dbfs=-12.0)
    ducked = tx.duck_pcm(bg, ratio=FIXTURE["duck_ratio"])
    ratio = 10 ** ((tx.pcm_rms_dbfs(ducked)
                    - tx.pcm_rms_dbfs(bg)) / 20.0)
    assert abs(ratio - 0.20) < 0.02
    assert tx.DUCK_RATIO == 0.20


def test_streaming_first_chunk_42_chars_first_word_0_8s():
    text = ("Ho gaya Teji, kaam pura ho gaya hai aur result screen "
            "par dikh raha hai. Dusri line bhi yahi hai, aaram se "
            "padh lo.")
    chunks = tx.split_streaming_chunks(text)
    assert len(chunks[0]) <= FIXTURE["streaming"]["first_chunk_max_chars"]
    assert " ".join(chunks) == text

    # Fake engine: 6 ms per char synth. First chunk audio must be
    # ready (first word) within 0.8 s, and yielded BEFORE later
    # chunks are even synthesized (true streaming, not batch).
    calls = []

    class FakeEngine:
        describe: ClassVar = {"engine": "fake-piper",
                              "installed": True}

        def synthesize(self, t, voice_id, preset=None):
            calls.append(t)
            import io
            import wave
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(22050)
                w.writeframes(_sine_pcm(seconds=0.2, rate=22050))
            return buf.getvalue()

    adapter = LiveTtsAdapter(FakeEngine())
    gen = adapter.synthesize(text, "", "hinglish")
    first = next(gen)
    assert first  # first audio out
    assert len(calls) == 1, calls  # rest not synthesized yet
    assert len(calls[0]) <= 42
    # Fixture timing model: first-word latency estimate <= 0.8 s.
    assert tx.estimate_first_word_s(chunks[0]) <= \
        FIXTURE["streaming"]["first_word_max_s"]
    rest = list(gen)
    assert rest and len(calls) == len(chunks)


def test_piper_command_carries_preset(tmp_path):
    eng = PiperEngine(tmp_path, binary="piper")
    cmd = eng.build_command("hi_IN-rohan-medium",
                            tx.PRESETS["cheerful"], "out.wav")
    assert "--length-scale" in cmd
    assert "--sentence-silence" in cmd
    ls = float(cmd[cmd.index("--length-scale") + 1])
    assert abs(ls - tx.PRESETS["cheerful"].length_scale) < 1e-6


def test_pitch_shift_moves_frequency():
    pcm = _sine_pcm(freq=200.0, seconds=0.5)
    up = tx.pitch_shift_pcm(pcm, semitones=12.0)
    # +12 semitones by resample: half the samples, double freq.
    assert abs(len(up) - len(pcm) // 2) <= 4
    same = tx.pitch_shift_pcm(pcm, semitones=0.0)
    assert same == pcm


def test_kokoro_list_only_no_download():
    items = tx.KOKORO_DOWNLOAD_LIST
    assert items and all(i["needs_teji_go"] for i in items)
    assert all(i["downloaded"] is False for i in items)
    src = Path(tx.__file__).read_text()
    for banned in ("urllib", "requests", "http.client", "socket"):
        assert banned not in src
