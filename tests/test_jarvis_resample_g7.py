"""G7 Jarvis resample: Piper Rohan speaks at 22050 Hz, the live
voice protocol wants PCM16 at 16000 Hz. wav_to_pcm16 refused any
rate but 16000, so LiveTtsAdapter died on every real Rohan reply.
Resample locally (stdlib only); the strict default stays strict so
a wrong-rate mic WAV is still caught as a bug."""
import io
import pathlib
import struct
import sys
import types
import wave

# Stub sibling modules so local_voice imports standalone in this tree.
for name, attrs in {
    "ora_dot.silero_vad": {"vad_status": lambda d: {"engine": "energy"}},
    "ora_dot.voice": {"BargeInController": object,
                      "pcm16_rms": lambda b: 0.0},
    "ora_dot.voice_settings": {
        "ASR_LANGUAGES": ("en-US", "en-IN", "hi-IN", "pa-IN"),
        "REPLY_LANGUAGES": ("en", "hi", "hinglish")},
}.items():
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules.setdefault(name, mod)
pkg = types.ModuleType("ora_dot")
pkg.__path__ = [str(pathlib.Path(__file__).resolve().parents[1]
                    / "backend" / "ora_dot")]
sys.modules.setdefault("ora_dot", pkg)

from ora_dot import local_voice as lv


def _wav(samples, rate, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def test_rohan_22050_resamples_to_16000():
    # 1 second of constant tone at Rohan's 22050 Hz.
    wav = _wav([1000] * 22050, 22050)
    pcm = lv.wav_to_pcm16(wav, resample=True)
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    assert len(samples) == 16000  # 1 s at 16 kHz, duration kept
    assert all(s == 1000 for s in samples)  # constant stays constant


def test_resample_keeps_shape_not_silence():
    # Ramp up then down; resampled peak must survive near the middle.
    src = [int(10000 * i / 11025) for i in range(11025)]
    src += [int(10000 * (1 - i / 11025)) for i in range(11025)]
    pcm = lv.wav_to_pcm16(_wav(src, 22050), resample=True)
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    assert len(samples) == 16000
    assert max(samples) > 9000
    assert samples[0] == 0


def test_strict_default_still_refuses_wrong_rate():
    wav = _wav([0] * 100, 22050)
    try:
        lv.wav_to_pcm16(wav)
    except lv.VoiceError as exc:
        assert "16000" in exc.reason
    else:
        raise AssertionError("22050 Hz accepted without resample")


class RohanTts:
    def __init__(self):
        self.describe = {"engine": "piper", "installed": True}

    def synthesize(self, text, voice_id):
        assert voice_id == "hi_IN-rohan-medium"
        return _wav([500] * 22050, 22050)  # Piper medium = 22050 Hz


def test_live_tts_adapter_speaks_rohan_22050():
    tts = lv.LiveTtsAdapter(RohanTts())
    chunks = list(tts.synthesize("namaste", "", "hinglish"))
    pcm = b"".join(chunks)
    assert len(pcm) == 16000 * 2  # 1 s of PCM16 at 16 kHz
    assert set(struct.unpack(f"<{len(pcm) // 2}h", pcm)) == {500}
