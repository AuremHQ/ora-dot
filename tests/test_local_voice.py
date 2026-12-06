"""Tests for local voice engines (lane E, Nov 26 — v2 items 2.1 / 2.2 /
2.7 / 2.12 / 2.13 / 2.14 / 9.3).

No Ollama, no mic, no speaker, no GPU: engines are fakes or the
real stdlib-only paths (EchoGuard, PTT session, WAV helpers). The
real faster-whisper / Piper binaries are NOT installed on the VM, so
detection must honestly report them missing — that is itself tested.
"""

import io
import struct
import sys
import wave
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import local_voice
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.voice import constant_frame

TREE = Path(__file__).resolve().parents[1]


def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def _authed_client(tmp_path):
    client = _client(tmp_path)
    client.get("/api/health", headers={"host": "127.0.0.1:8898"})
    token = (tmp_path / "desktop-token").read_text(
        encoding="utf-8").strip()
    return client, {"host": "127.0.0.1:8898", "x-ora-dot-token": token}


class FakeStt:
    """Pretends to be faster-whisper: deterministic, local-only."""

    describe: ClassVar[dict] = {"engine": "fake-stt", "installed": True,
                "local_only": True}

    def transcribe(self, pcm, language):
        assert pcm, "fake STT got empty audio"
        return {"text": "hello dot", "language": language or "en"}


class FakeTts:
    """Pretends to be Piper: returns a 0.1 s silent WAV."""

    describe: ClassVar[dict] = {"engine": "fake-tts", "installed": True,
                "local_only": True}

    def synthesize(self, text, voice_id):
        assert text.strip(), "fake TTS got empty text"
        return local_voice.pcm16_to_wav(b"\x00\x00" * 1600)


def _registry_with_fakes(tmp_path):
    registry = local_voice.EngineRegistry(
        tmp_path, stt=FakeStt(), tts=FakeTts())
    local_voice._REGISTRIES[str(tmp_path)] = registry
    return registry


# --- language resolution (2.14) -------------------------------------------

def test_stt_language_map_and_hinglish_auto():
    assert local_voice.resolve_stt_language("en-IN", "en") == "en"
    assert local_voice.resolve_stt_language("en-US", "en") == "en"
    assert local_voice.resolve_stt_language("hi-IN", "hi") == "hi"
    assert local_voice.resolve_stt_language("pa-IN", "en") == "pa"
    # Hinglish auto-detects: whisper outputs Roman, which is how
    # Teji speaks Hinglish. Pinning "hi" would force Devanagari.
    assert local_voice.resolve_stt_language("en-IN", "hinglish") is None
    assert local_voice.resolve_stt_language("hi-IN", "hinglish") is None


def test_stt_language_rejects_bad_asr():
    try:
        local_voice.resolve_stt_language("xx-YY", "en")
    except local_voice.VoiceError as exc:
        assert "asr_language" in exc.reason
        assert exc.retryable is False
    else:
        raise AssertionError("bad asr_language was accepted")


def test_tts_voice_map_and_punjabi_gap():
    assert local_voice.resolve_tts_voice("en") == "en_US-lessac-medium"
    assert local_voice.resolve_tts_voice("hi") == "hi_IN-pratham-medium"
    # Hinglish is spoken with the Hindi voice (same mapping the
    # browser path already uses).
    assert local_voice.resolve_tts_voice("hinglish") == \
        "hi_IN-pratham-medium"
    # Punjabi has NO Piper voice and is not a reply language either:
    # asking for pa-IN read-aloud is refused with the valid list,
    # never silently spoken in English.
    try:
        local_voice.resolve_tts_voice("pa-IN")
    except local_voice.VoiceError as exc:
        assert "pa-IN" in exc.reason
        assert "reply_language" in exc.reason
        assert exc.retryable is False
    else:
        raise AssertionError("Punjabi TTS silently succeeded")
    # And the voice table itself has no Punjabi entry to fall back on.
    assert "pa" not in local_voice.REPLY_TO_PIPER_VOICE


# --- WAV helpers ------------------------------------------------------------

def test_pcm_wav_roundtrip_and_stereo_downmix():
    pcm = constant_frame(0.1)  # 20 ms at 16 kHz
    wav = local_voice.pcm16_to_wav(pcm)
    assert wav[:4] == b"RIFF"
    assert local_voice.wav_to_pcm16(wav) == pcm
    # Stereo WAV downmixes to mono (left channel).
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack("<4h", 1000, 2000, 3000, 4000))
    assert local_voice.wav_to_pcm16(buf.getvalue()) == \
        struct.pack("<2h", 1000, 3000)


def test_wav_helpers_reject_non_wav_and_wrong_rate():
    for bad in (b"not audio at all", b""):
        try:
            local_voice.wav_to_pcm16(bad)
        except local_voice.VoiceError as exc:
            assert exc.retryable is True
        else:
            raise AssertionError("non-WAV was accepted")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\x00\x00" * 100)
    try:
        local_voice.wav_to_pcm16(buf.getvalue())
    except local_voice.VoiceError as exc:
        assert "16000" in exc.reason
    else:
        raise AssertionError("44.1 kHz WAV was accepted")


# --- echo guard (2.13) ------------------------------------------------------

def test_echo_guard_gates_while_speaking_forwards_when_silent():
    guard = local_voice.EchoGuard()
    dot_frame = constant_frame(0.2 * guard.echo_gain)
    # Silent: frames forward to STT.
    assert guard.feed_mic(dot_frame, 0.0) == local_voice.STATE_FORWARD
    # Speaking: the same echo-level frame is gated, never forwarded.
    guard.start_playback()
    for _ in range(50):
        assert guard.feed_mic(dot_frame, 0.2) == local_voice.STATE_GATED
    assert guard.frames_gated == 50
    assert guard.frames_forwarded == 1
    assert guard.false_turns == 0
    # After playback ends + tail, frames forward again.
    guard.end_playback()
    import time
    time.sleep(guard.tail_s + 0.05)
    assert guard.feed_mic(dot_frame, 0.0) == local_voice.STATE_FORWARD


def test_echo_guard_interrupt_still_works_over_speech():
    guard = local_voice.EchoGuard()
    guard.start_playback()
    dot_frame = constant_frame(0.2 * guard.echo_gain)
    loud = constant_frame(0.3)
    # Dot-only: gated, no interrupt.
    assert guard.feed_mic(dot_frame, 0.2) == local_voice.STATE_GATED
    # A human interrupting loudly over Dot: interrupt (2 frames).
    assert guard.feed_mic(loud, 0.2) == local_voice.STATE_GATED
    assert guard.feed_mic(loud, 0.2) == local_voice.STATE_INTERRUPT
    assert guard.interrupts == 1


def test_measure_echo_false_turns_is_zero_vs_spike_baseline():
    """The v2 list's "8-37 false turns" is REAL (spike run,
    spike_selfconv_161440.json: 8 / 37 / 28 per 5 min at NLMS gains
    0.3 / 0.6 / 1.0, plus 8 in 1 min raw mic). The guard's measured
    rate on the same 5-minute window of synthetic Dot-only audio
    must be 0 — it forwards nothing to STT while Dot speaks."""
    assert local_voice.SPIKE_FALSE_TURNS_PER_5MIN == {
        "gain_0.3": 8, "gain_0.6": 37, "gain_1.0": 28}
    assert local_voice.SPIKE_FALSE_TURNS_RAW_1MIN == 8
    result = local_voice.measure_echo_false_turns()
    assert result["minutes"] == 5.0
    assert result["frames"] == 15000
    assert result["frames_gated"] == 15000
    assert result["forwarded_while_speaking"] == 0
    assert result["false_turns_measured"] == 0
    assert result["guard_failed"] is False
    assert result["synthetic"] is True
    assert result["spike_baseline_false_turns_per_5min"] == {
        "gain_0.3": 8, "gain_0.6": 37, "gain_1.0": 28}


# --- push-to-talk session (2.7, engine side) --------------------------------

def _speech_frames(n, rms=0.3):
    return [constant_frame(rms) for _ in range(n)]


def test_ptt_ends_on_silence_after_speech():
    session = local_voice.PushToTalkSession()
    for frame in _speech_frames(50):  # 1 s of speech
        assert session.feed(frame) is None
    ended = None
    for _ in range(200):  # silence follows
        ended = session.feed(constant_frame(0.0))
        if ended is not None:
            break
    assert ended == "silence"
    result = session.result()
    assert result["ended_by"] == "silence"
    assert result["speech_s"] == 1.0
    assert len(result["audio"]) == len(session.frames) * 640


def test_ptt_release_ends_turn_and_short_turn_refused():
    session = local_voice.PushToTalkSession()
    for frame in _speech_frames(25):  # 0.5 s of speech
        session.feed(frame)
    assert session.release() == "release"
    assert session.result()["ended_by"] == "release"
    # A tap (under 0.3 s of speech) is noise, not a question.
    short = local_voice.PushToTalkSession()
    for frame in _speech_frames(5):  # 0.1 s
        short.feed(frame)
    short.release()
    try:
        short.result()
    except local_voice.VoiceError as exc:
        assert "Too short" in exc.reason
        assert exc.retryable is True
    else:
        raise AssertionError("0.1 s turn was accepted")


def test_ptt_timeout_caps_long_turns():
    session = local_voice.PushToTalkSession(max_s=1.0)
    ended = None
    for _ in range(100):
        ended = session.feed(constant_frame(0.3))
        if ended is not None:
            break
    assert ended == "timeout"


def test_local_mic_source_reports_missing_package_plainly():
    # sounddevice is not installed on the VM: the error must say so
    # with the install hint, not crash with ImportError.
    mic = local_voice.LocalMicSource()
    try:
        mic.start()
    except local_voice.VoiceError as exc:
        assert "sounddevice" in exc.reason
        assert "pip install sounddevice" in exc.hint
    else:
        mic.stop()
        raise AssertionError("mic started on a VM with no mic")


# --- int8 (Part E G41) + VAD status (G40) -------------------------------

def test_faster_whisper_is_int8_on_cpu_and_cuda():
    """Part E G41 specifies int8 — on CPU and CUDA alike. The engine
    is not installed on the VM, so this tests the constructor only
    (no model load)."""
    cpu = local_voice.FasterWhisperEngine(device="cpu")
    assert cpu.compute_type == "int8"
    assert cpu.describe["compute_type"] == "int8"
    cuda = local_voice.FasterWhisperEngine(device="cuda")
    assert cuda.compute_type == "int8"
    assert cuda.describe["device"] == "cuda"


def test_detect_engines_reports_vad_status(tmp_path):
    status = local_voice.detect_engines(tmp_path)
    assert "vad" in status
    assert status["vad"]["engine"] == "silero"
    # No model on the VM: Silero not installed, energy fallback named.
    assert status["vad"]["installed"] is False
    assert status["vad"]["fallback"] == "energy"

def test_detect_engines_honest_on_vm_without_engines(tmp_path):
    status = local_voice.detect_engines(tmp_path)
    assert status["local_only"] is True
    # The VM has no faster-whisper, no piper, no whisper-cli: both
    # engines must report missing with a reason + hint, never claim
    # local voice works.
    assert status["stt"]["installed"] is False
    assert "reason" in status["stt"] and "hint" in status["stt"]
    assert status["tts"]["installed"] is False
    assert "reason" in status["tts"] and "hint" in status["tts"]
    # Kokoro is BLOCKED by the spike finding, stated plainly.
    assert status["tts"]["kokoro"]["installed"] is False
    assert "BLOCKED" in status["tts"]["kokoro"]["reason"]
    assert "onnxruntime" in status["tts"]["kokoro"]["reason"]
    # The voices dir is named in the status so the pane can show it.
    assert status["voices_dir"].endswith("voices")


def test_no_network_in_audio_path():
    """Privacy is the point (9.3): no network import anywhere in
    the audio path. If this test fails, an engine is phoning home."""
    src = (TREE / "backend" / "ora_dot" / "local_voice.py").read_text(
        encoding="utf-8")
    for banned in ("import urllib", "import requests", "import httpx",
                   "import socket", "http.client", "urlopen",
                   "requests.", "httpx."):
        assert banned not in src, f"network use in audio path: {banned}"
    voice_src = (TREE / "backend" / "ora_dot" / "voice.py").read_text(
        encoding="utf-8")
    for banned in ("import urllib", "import requests", "import httpx",
                   "import socket"):
        assert banned not in voice_src


# --- API ---------------------------------------------------------------------

def test_api_engines_reports_missing_engines_honestly(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/voice/engines")
    assert r.status_code == 200
    body = r.json()
    assert body["local_only"] is True
    assert body["stt"]["installed"] is False
    assert body["tts"]["installed"] is False
    assert body["tts"]["kokoro"]["installed"] is False


def test_api_echo_returns_measured_zero(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/voice/echo")
    assert r.status_code == 200
    body = r.json()
    assert body["false_turns_measured"] == 0
    assert body["synthetic"] is True
    assert body["spike_baseline_false_turns_per_5min"] == {
        "gain_0.3": 8, "gain_0.6": 37, "gain_1.0": 28}


def test_api_transcribe_with_fake_engine(tmp_path):
    _registry_with_fakes(tmp_path)
    client = _client(tmp_path)
    pcm = constant_frame(0.3) * 50  # 1 s of speech
    r = client.post("/api/voice/transcribe", content=pcm,
                    headers={"Content-Type": "audio/x-pcm16"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["text"] == "hello dot"
    assert body["local_only"] is True
    # Hinglish auto-detect: language None in, "en" out from the fake.
    r = client.post("/api/voice/transcribe?language=hi-IN", content=pcm,
                    headers={"Content-Type": "audio/x-pcm16"})
    assert r.json()["ok"] is True


def test_api_transcribe_silence_refused_by_vad_gate(tmp_path):
    """G40: 1 s of silence never reaches STT — the VAD gate refuses
    it first. The counting fake proves STT was never called."""
    calls = {"n": 0}

    class CountingStt(FakeStt):
        def transcribe(self, pcm, language):
            calls["n"] += 1
            return super().transcribe(pcm, language)

    registry = local_voice.EngineRegistry(
        tmp_path, stt=CountingStt(), tts=FakeTts())
    local_voice._REGISTRIES[str(tmp_path)] = registry
    client = _client(tmp_path)
    silence = constant_frame(0.0) * 50  # 1 s of silence
    r = client.post("/api/voice/transcribe", content=silence,
                    headers={"Content-Type": "audio/x-pcm16"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "No speech detected" in body["error"]
    assert body["retryable"] is True
    assert calls["n"] == 0
    # Loud audio still passes the gate to STT.
    r = client.post("/api/voice/transcribe",
                    content=constant_frame(0.3) * 50,
                    headers={"Content-Type": "audio/x-pcm16"})
    assert r.json()["ok"] is True
    assert calls["n"] == 1


def test_api_transcribe_missing_engine_fails_plainly(tmp_path):
    client = _client(tmp_path)  # no engines on the VM
    pcm = constant_frame(0.3) * 50
    r = client.post("/api/voice/transcribe", content=pcm,
                    headers={"Content-Type": "audio/x-pcm16"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "error" in body and "hint" in body
    assert body["retryable"] is False
    assert "faster-whisper" in body["hint"]


def test_api_transcribe_rejects_empty_and_bad_language(tmp_path):
    _registry_with_fakes(tmp_path)
    client = _client(tmp_path)
    r = client.post("/api/voice/transcribe", content=b"",
                    headers={"Content-Type": "audio/x-pcm16"})
    assert r.json()["ok"] is False
    r = client.post("/api/voice/transcribe?language=xx-YY",
                    content=constant_frame(0.3),
                    headers={"Content-Type": "audio/x-pcm16"})
    assert r.json()["ok"] is False
    assert "asr_language" in r.json()["error"]


def test_api_transcribe_accepts_wav(tmp_path):
    _registry_with_fakes(tmp_path)
    client = _client(tmp_path)
    wav = local_voice.pcm16_to_wav(constant_frame(0.3) * 50)
    r = client.post("/api/voice/transcribe", content=wav,
                    headers={"Content-Type": "audio/wav"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["text"] == "hello dot"


def test_api_speak_with_fake_engine_returns_wav(tmp_path):
    _registry_with_fakes(tmp_path)
    client = _client(tmp_path)
    r = client.post("/api/voice/speak",
                    json={"text": "Hello, Teji", "reply_language": "en"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    assert r.content[:4] == b"RIFF"
    assert local_voice.wav_to_pcm16(r.content) == b"\x00\x00" * 1600


def test_api_speak_missing_engine_fails_with_text_to_read(tmp_path):
    client = _client(tmp_path)  # no Piper on the VM
    r = client.post("/api/voice/speak",
                    json={"text": "Hello, Teji", "reply_language": "en"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "Piper" in body["error"] or "Piper" in body["hint"]
    # Graceful failure (2.12): the text stays readable + retryable
    # info, so the user loses nothing when voice fails.
    assert body["text_to_read"] == "Hello, Teji"


def test_api_speak_rejects_empty_and_too_long(tmp_path):
    _registry_with_fakes(tmp_path)
    client = _client(tmp_path)
    assert client.post("/api/voice/speak",
                       json={"text": "  "}).json()["ok"] is False
    assert client.post("/api/voice/speak",
                       json={"text": "x" * 5001}).json()["ok"] is False
    # Punjabi read-aloud has no Piper voice: plain refusal.
    body = client.post(
        "/api/voice/speak",
        json={"text": "sat sri akal", "reply_language": "pa-IN"}).json()
    assert body["ok"] is False


def test_api_voice_failures_are_audited(tmp_path):
    from ora_dot import audit

    client = _client(tmp_path)  # no engines: speak fails
    client.post("/api/voice/speak",
                json={"text": "Hello", "reply_language": "en"})
    db = Database(tmp_path / "test.sqlite3")
    events = [e for e in audit.list_events(db, limit=5)
              if e["kind"] == "voice"]
    assert len(events) == 1
    assert events[0]["action"] == "speak"
    assert events[0]["status"] == "failed"


def test_api_new_voice_routes_need_token(tmp_path):
    client, auth = _authed_client(tmp_path)
    unauth = {"host": "127.0.0.1:8898"}
    unauth_post = {"host": "127.0.0.1:8898",
                   "origin": "http://127.0.0.1:8898"}
    for method, path in (
            ("GET", "/api/voice/engines"),
            ("GET", "/api/voice/echo"),
            ("POST", "/api/voice/transcribe"),
            ("POST", "/api/voice/speak")):
        headers = unauth_post if method == "POST" else unauth
        kwargs: dict = {"headers": headers}
        if method == "POST":
            kwargs["json"] = {"text": "hi"} if "speak" in path else {}
            if "transcribe" in path:
                kwargs = {"headers": headers,
                          "content": constant_frame(0.3)}
        r = getattr(client, method.lower())(path, **kwargs)
        assert r.status_code == 401, (method, path, r.status_code)
    # With the desktop token: never 401.
    for method, path in (
            ("GET", "/api/voice/engines"),
            ("GET", "/api/voice/echo")):
        r = getattr(client, method.lower())(path, headers=auth)
        assert r.status_code != 401, (method, path, r.status_code)
