"""Lane I — live full-duplex voice loop (Dot v2 2.3, 2.4, 2.8, 2.10).

The session state machine, the WebSocket transport, the published
latency numbers, and the voice-respects-instructions rule — all with
deterministic fake engines. No mic, no speaker, no Ollama, no cloud:
the fake STT/TTS stand in for lane E's local engines (whisper.cpp /
Piper) behind the same protocols, so these tests prove the loop and
the plug point, not the engines. The live-mic proof with Teji on the
PC is still owed (see REPORT.md).
"""

import asyncio
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import live_voice
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.live_voice import (
    LatencyTracker,
    LiveVoiceSession,
    TurnLatency,
    UtteranceDetector,
    contains_interrupt_word,
    engines_available,
    get_engines,
    load_turn_stats,
    record_turn_latency,
    register_engines,
    speakable_text,
    voice_system_addendum,
)
from ora_dot.voice import constant_frame
from starlette.websockets import WebSocketDisconnect

LOUD = constant_frame(0.3)
SILENCE = constant_frame(0.0)
ECHO_FRAME = constant_frame(0.2 * 0.0388)


class FakeSTT:
    """Deterministic STT: returns the queued transcripts in order."""

    engine_name = "fake-stt (test only)"

    def __init__(self, transcripts):
        self.transcripts = list(transcripts)
        self.calls = []

    def transcribe(self, audio, sample_rate, language):
        self.calls.append((len(audio), sample_rate, language))
        if not self.transcripts:
            return ""
        return self.transcripts.pop(0)


class FakeTTS:
    """Deterministic TTS: N chunks of steady PCM, optionally slow
    (so a test can barge in while Dot is still speaking)."""

    engine_name = "fake-tts (test only)"

    def __init__(self, chunks=3, delay_s=0.0):
        self.chunks = chunks
        self.delay_s = delay_s
        self.calls = []

    def synthesize(self, text, voice, language):
        self.calls.append((text, voice, language))
        for _ in range(self.chunks):
            if self.delay_s:
                time.sleep(self.delay_s)
            yield constant_frame(0.1)


@pytest.fixture
def fake_engines():
    """Fake engines registered for one test, restored after."""
    before = get_engines()
    stt = FakeSTT(["hello dot"])
    tts = FakeTTS()
    register_engines(stt, tts)
    try:
        yield stt, tts
    finally:
        register_engines(*before)


def _session(stt=None, tts=None, **kwargs):
    return LiveVoiceSession(
        stt or FakeSTT(["hello dot"]), tts or FakeTTS(), **kwargs)


def _run(coro):
    return asyncio.run(coro)


async def _drain(session, timeout_s=5.0):
    """Collect session events until it is listening again."""
    events = []
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            event = await asyncio.wait_for(
                session.events.get(), timeout=0.5)
        except TimeoutError:
            break
        events.append(event)
        if event.get("type") == "turn_latency":
            break
        if event.get("type") == "error" and session.state == "listening":
            break
    return events


# --- speakable text ----------------------------------------------------------

def test_speakable_text_strips_markdown_links_and_urls():
    assert speakable_text(
        "See **this** [guide](https://example.com/x) for details."
    ) == "See this guide for details."
    assert speakable_text("Run `pip install x` now.") == "Run pip install x now."
    assert speakable_text("```python\nprint(1)\n``` done") == "code done"
    assert speakable_text("# Title\n\n- one\n- two") == "Title one two"
    assert speakable_text("  lots   of   space  ") == "lots of space"


# --- interrupt words ---------------------------------------------------------

def test_interrupt_words_need_whole_words():
    assert contains_interrupt_word("Ruko, English mein batao") is True
    assert contains_interrupt_word("bas, ruk") is True
    assert contains_interrupt_word("hey dot, suno") is True
    assert contains_interrupt_word("ek minute") is True
    assert contains_interrupt_word("basically this is fine") is False
    assert contains_interrupt_word("the bus is here") is False
    assert contains_interrupt_word("") is False
    assert contains_interrupt_word("hello, how are you?") is False


def test_voice_addendum_is_spoken_style_in_reply_language():
    en = voice_system_addendum("en")
    hi = voice_system_addendum("hinglish")
    assert "SPOKEN" in en
    assert "no markdown" in en
    assert "Speak in English" in en
    assert "Hinglish" in hi
    assert "Roman letters" in hi
    assert "temperature" not in en.lower()
    assert en != hi


# --- utterance endpointing ---------------------------------------------------

def test_detector_ignores_silence_then_ends_on_quiet():
    det = UtteranceDetector()
    for _ in range(50):
        assert det.feed(SILENCE) is None
    assert det.feed(LOUD) == "speech_started"
    for _ in range(14):  # 15 frames = 300 ms of speech
        det.feed(LOUD)
    assert det.feed(SILENCE) is None  # quiet, but not 1.5 s yet
    result = None
    for _ in range(80):
        result = det.feed(SILENCE)
        if result == "utterance_end":
            break
    assert result == "utterance_end"
    audio = det.take_audio()
    assert len(audio) > 0
    assert len(audio) % (320 * 2) == 0


def test_detector_caps_long_monologues():
    det = UtteranceDetector(max_utterance_ms=1000)
    assert det.feed(LOUD) == "speech_started"
    result = None
    for _ in range(60):
        result = det.feed(LOUD)
        if result == "utterance_end":
            break
    assert result == "utterance_end"


# --- latency tracker + persistence -------------------------------------------

def test_latency_tracker_p95_and_target_count():
    tracker = LatencyTracker(measured_with="fake")
    for total in (100.0, 200.0, 300.0, 400.0, 500.0):
        tracker.record(TurnLatency(
            turn_id=f"t{total}", started_at="2026-11-26T00:00:00",
            stt_ms=10.0, think_ms=50.0, tts_first_ms=20.0,
            total_ms=total, engine="fake"))
    summary = tracker.summary()
    assert summary["count"] == 5
    assert summary["p50_total_ms"] == 300.0
    assert summary["p95_total_ms"] == 500.0
    assert summary["target_met_count"] == 5  # all under 1200 ms
    assert summary["measured_with"] == "fake"


def test_turn_latency_roundtrip_to_db(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    assert "voice_latency_turns" in {
        r[0] for r in db.query(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    record_turn_latency(db, TurnLatency(
        turn_id="t1", started_at="2026-11-26T00:00:00", stt_ms=10.0,
        think_ms=50.0, tts_first_ms=20.0, total_ms=800.0,
        engine="fake-stt/fake-tts"))
    record_turn_latency(db, TurnLatency(
        turn_id="t2", started_at="2026-11-26T00:01:00", stt_ms=10.0,
        think_ms=50.0, tts_first_ms=20.0, total_ms=1500.0,
        engine="fake-stt/fake-tts"))
    stats = load_turn_stats(db)
    assert stats["count"] == 2
    assert stats["p50_total_ms"] == 800.0
    assert stats["p95_total_ms"] == 1500.0
    assert stats["target_met_count"] == 1
    assert stats["engine"] == "fake-stt/fake-tts"


def test_turn_latency_stores_no_transcript_or_reply(tmp_path):
    """The latency table holds timings + engine only — never what
    was said (v12 design)."""
    db = Database(tmp_path / "test.sqlite3")
    record_turn_latency(db, TurnLatency(
        turn_id="t-secret", started_at="2026-11-26T00:00:00",
        stt_ms=1.0, think_ms=2.0, tts_first_ms=3.0, total_ms=4.0,
        engine="fake"))
    cols = {r[1] for r in db.query("PRAGMA table_info(voice_latency_turns)")}
    assert "transcript" not in cols and "reply" not in cols
    assert "content" not in cols and "text" not in cols


# --- session: barge-in state machine ------------------------------------------

def test_session_barge_in_stops_then_confirms_interrupt():
    stopped = []
    session = _session(on_stop_run=lambda: stopped.append(1))
    session.start()
    assert session.state == "listening"
    # Fake a speaking turn: state speaking, gate live.
    session.state = "speaking"
    session.controller.start_speaking()
    assert session.feed_mic(ECHO_FRAME) == []
    events = session.feed_mic(LOUD) + session.feed_mic(LOUD)
    assert len(events) == 1
    assert events[0]["type"] == "stopped"
    assert events[0]["reason"] == "barge_in"
    assert session.state == "confirming"
    # V9 (Teji 2026-12-18): barge awaaz rokta hai, task cancel
    # nahi — on_stop_run (agent run kill) call nahi hota.
    assert stopped == []
    result = session.confirm(transcript="ruko, english mein batao")
    assert result["confirmed"] is True
    assert session.state == "listening"


def test_session_false_stop_resumes_and_replays():
    async def main():
        resumed = []
        session = _session(on_resume=lambda: resumed.append(1))
        session.start()
        session.last_reply = "Sure, here is the answer."
        session.state = "speaking"
        session.controller.start_speaking()
        session.feed_mic(LOUD)
        session.feed_mic(LOUD)
        assert session.state == "confirming"
        result = session.confirm(transcript="sorry, that was a cough")
        assert result["confirmed"] is False
        assert session.state == "speaking"
        assert resumed == [1]
        assert session.start_replay() is True
        await _drain(session)
        assert session.state == "listening"

    _run(main())


def test_session_confirm_without_words_resumes_safely():
    """No transcript and no detector: the safe default is resume,
    never a hang in confirming (matches voice.py's NullDetector)."""
    session = _session()
    session.start()
    session.state = "speaking"
    session.controller.start_speaking()
    session.feed_mic(LOUD)
    session.feed_mic(LOUD)
    assert session.confirm()["confirmed"] is False
    assert session.state == "speaking"


def test_session_gate_ignores_dot_only_speech():
    session = _session()
    session.start()
    session.state = "speaking"
    session.controller.start_speaking()
    # Dot is playing at the reference level: the mic hears only the
    # echo, which must never trip the gate.
    session.playback_rms = 0.2
    for _ in range(200):
        assert session.feed_mic(ECHO_FRAME) == []
    assert session.controller.stops == 0


# --- session: full turn with fake engines --------------------------------------

async def _fake_run_chat(transcript, conversation_id, addendum):
    assert "SPOKEN" in addendum
    return {"reply": "Hello! How can I help?",
            "status": "ok", "conversation_id": "c-voice"}


def test_session_full_turn_speaks_and_records_latency(tmp_path):
    async def main():
        session = _session()
        session.attach_db(Database(tmp_path / "test.sqlite3"))
        session.start()
        assert session.start_turn("hello dot", _fake_run_chat,
                                  time.monotonic() * 1000.0) is True
        events = await _drain(session)
        types = [e["type"] for e in events]
        assert "transcript" in types
        assert "reply_text" in types
        assert types.count("audio") == 3
        assert "turn_latency" in types
        assert session.state == "listening"
        assert session.conversation_id == "c-voice"
        assert session.last_reply == "Hello! How can I help?"
        assert len(session.turns) == 1
        turn = session.turns[0]
        assert turn.total_ms > 0
        assert turn.engine.startswith("stt=fake-stt")
        assert session.tracker.summary()["count"] == 1
        stats = load_turn_stats(Database(tmp_path / "test.sqlite3"))
        assert stats["count"] == 1
        return events

    _run(main())


def test_session_turn_failure_is_honest_and_keeps_listening():
    async def _failing_run(transcript, conversation_id, addendum):
        return {"reply": None, "status": "failed",
                "conversation_id": "c-voice"}

    async def main():
        session = _session()
        session.start()
        assert session.start_turn("hello dot", _failing_run,
                                  time.monotonic() * 1000.0) is True
        events = await _drain(session)
        errors = [e for e in events if e["type"] == "error"]
        assert len(errors) == 1
        assert errors[0]["code"] == "turn_failed"
        assert session.state == "listening"
        assert session.failures == 1
        assert session.last_reply is None

    _run(main())


def test_session_barge_in_mid_speech_cancels_turn():
    async def main():
        tts = FakeTTS(chunks=50, delay_s=0.01)
        session = _session(tts=tts)
        session.start()
        assert session.start_turn("hello dot", _fake_run_chat,
                                  time.monotonic() * 1000.0) is True
        # Wait until Dot is actually speaking (audio flowing).
        deadline = time.monotonic() + 5.0
        while session.state != "speaking" and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert session.state == "speaking"
        events = session.feed_mic(LOUD) + session.feed_mic(LOUD)
        assert len(events) == 1
        assert events[0]["type"] == "stopped"
        assert session.state == "confirming"
        # The cancelled turn task ends without a latency record.
        await asyncio.sleep(0.2)
        assert session.turns == []
        result = session.confirm(transcript="ruko")
        assert result["confirmed"] is True
        assert session.state == "listening"

    _run(main())


def test_session_second_turn_while_busy_is_refused_not_lost():
    async def main():
        session = _session(tts=FakeTTS(chunks=50, delay_s=0.01))
        session.start()
        assert session.start_turn("first", _fake_run_chat,
                                  time.monotonic() * 1000.0) is True
        # Still thinking/speaking: a second turn is refused (False)
        # instead of queueing silently behind the first.
        assert session.start_turn("second", _fake_run_chat,
                                  time.monotonic() * 1000.0) is False
        await _drain(session)
        assert session.state == "listening"

    _run(main())


# --- 2.10: voice turns use the same instructions as text ----------------------

def test_voice_turn_sees_approved_instructions_like_text(tmp_path):
    """The 2.10 proof at the agent level: an approved memory item
    (kind 'instruction') and the voice addendum BOTH reach the
    model in a voice turn — voice never gets a different prompt."""
    from ora_dot import agent, memory

    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    memory.propose_memory(
        db, "how-to-answer", "instruction",
        "Always answer in Hinglish and call the user Teji.",
        approved=True)
    seen: dict = {}

    class CapturingAdapter:
        def chat(self, messages, tools=None, model=None):
            seen["messages"] = messages
            return {"role": "assistant", "content": "ok, Teji"}

    result = agent.run_chat(
        db, settings, CapturingAdapter(), "hello",
        system_addendum=voice_system_addendum("hinglish"))
    assert result["status"] == "ok"
    system = seen["messages"][0]["content"]
    assert "Always answer in Hinglish" in system
    assert "call the user Teji" in system
    assert "SPOKEN" in system
    assert "Hinglish" in system


# --- API: latency + live status --------------------------------------------------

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
            return {"role": "assistant", "content": "hello voice"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def test_api_latency_empty_is_honest_null_p95(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/voice/latency")
    assert r.status_code == 200
    body = r.json()
    assert body["turns"]["count"] == 0
    assert body["turns"]["p95_total_ms"] is None
    assert "No voice turn has been measured" in body["note"]
    assert body["first_useful_audio_target_ms"] == 1200
    assert body["barge_in"]["onset_to_stop_ms"] < 200
    assert body["spike_reference"]["tts_engines_working"] == "0 of 3"


def test_api_latency_reports_stored_turns(tmp_path):
    client = _client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    record_turn_latency(db, TurnLatency(
        turn_id="t1", started_at="2026-11-26T00:00:00", stt_ms=10.0,
        think_ms=50.0, tts_first_ms=20.0, total_ms=800.0,
        engine="fake"))
    r = client.get("/api/voice/latency")
    assert r.json()["turns"]["count"] == 1
    assert r.json()["turns"]["p95_total_ms"] == 800.0
    assert r.json()["measured_with"] == "fake"


def test_api_live_status_without_engine_is_honest(tmp_path, fake_engines):
    # Restore the unavailable engines for this check: the fixture
    # registered fakes, so put the defaults back first.
    register_engines(live_voice.UnavailableSTT(),
                     live_voice.UnavailableTTS())
    assert engines_available() is False
    client = _client(tmp_path)
    r = client.get("/api/voice/live/status")
    assert r.status_code == 200
    body = r.json()
    assert body["engine_available"] is False
    assert "No local speech engine" in body["note"]
    assert body["sessions"] == []


def test_api_live_status_with_fake_engines(tmp_path, fake_engines):
    assert engines_available() is True
    client = _client(tmp_path)
    r = client.get("/api/voice/live/status")
    assert r.json()["engine_available"] is True
    assert "fake-stt" in r.json()["stt"]
    assert "fake-tts" in r.json()["tts"]


# --- WebSocket: full loop + auth + engine refusal -------------------------------

def _recv(ws, timeout_s=10.0):
    """receive_json with a hard timeout, so a stuck socket fails the
    test instead of hanging the suite."""
    box: dict = {}

    def _do():
        try:
            box["msg"] = ws.receive_json()
        except Exception as e:  # noqa: BLE001
            box["error"] = e

    thread = threading.Thread(target=_do, daemon=True)
    thread.start()
    thread.join(timeout_s)
    if "msg" in box:
        return box["msg"]
    raise AssertionError(
        f"no websocket message within {timeout_s}s "
        f"(error: {box.get('error')})")


def test_ws_full_loop_with_fake_engines(tmp_path, fake_engines):
    client = _client(tmp_path)
    with client.websocket_connect("/api/voice/live") as ws:
        hello = _recv(ws)
        assert hello["type"] == "hello"
        assert hello["engine_available"] is True
        # Speak: 20 loud frames, then silence until the endpoint.
        for _ in range(20):
            ws.send_bytes(LOUD)
        for _ in range(80):
            ws.send_bytes(SILENCE)
        seen = []
        messages = []
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            msg = _recv(ws, timeout_s=15.0)
            seen.append(msg["type"])
            messages.append(msg)
            if msg["type"] == "turn_latency":
                break
        assert "transcript" in seen, seen
        assert "reply_text" in seen, seen
        assert seen.count("audio") == 3, seen
        assert "turn_latency" in seen, seen
        # The values are the real ones from the fake engine + stub model.
        transcript = next(m for m in messages if m["type"] == "transcript")
        assert transcript["text"] == "hello dot"
        reply = next(m for m in messages if m["type"] == "reply_text")
        assert reply["text"] == "hello voice"
        latency = next(m for m in messages if m["type"] == "turn_latency")
        assert latency["latency"]["total_ms"] > 0
        assert latency["latency"]["engine"].startswith("stt=fake-stt")


def test_ws_conversation_id_carries_into_thread(tmp_path, fake_engines):
    """Spec 15: connect with ?conversation_id= — the spoken turn is
    saved to that conversation and reply_text carries it, so the
    composer can append the spoken reply as TEXT to the open thread."""
    client = _client(tmp_path)
    with client.websocket_connect(
            "/api/voice/live?conversation_id=c-xyz") as ws:
        hello = _recv(ws)
        assert hello["type"] == "hello"
        assert hello["conversation_id"] == "c-xyz"
        for _ in range(20):
            ws.send_bytes(LOUD)
        for _ in range(80):
            ws.send_bytes(SILENCE)
        messages = []
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            msg = _recv(ws, timeout_s=15.0)
            messages.append(msg)
            if msg["type"] == "turn_latency":
                break
        reply = next(m for m in messages if m["type"] == "reply_text")
        assert reply["text"] == "hello voice"
        assert reply["conversation_id"] == "c-xyz"
    # The turn is in the conversation's saved history, as text.
    from ora_dot import agent

    db = Database(tmp_path / "test.sqlite3")
    history = agent.get_history(db, "c-xyz")
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[0]["content"] == "hello dot"
    assert history[1]["content"] == "hello voice"


def test_ws_barge_in_stops_speech(tmp_path, fake_engines):
    _, tts = fake_engines
    tts.chunks = 50
    tts.delay_s = 0.02
    client = _client(tmp_path)
    with client.websocket_connect("/api/voice/live") as ws:
        hello = _recv(ws)
        assert hello["engine_available"] is True
        for _ in range(20):
            ws.send_bytes(LOUD)
        for _ in range(80):
            ws.send_bytes(SILENCE)
        # Wait until Dot starts speaking, then interrupt loudly.
        deadline = time.monotonic() + 15.0
        speaking = False
        while time.monotonic() < deadline:
            msg = _recv(ws, timeout_s=15.0)
            if msg["type"] == "audio":
                speaking = True
                break
        assert speaking, "Dot never started speaking"
        ws.send_bytes(LOUD)
        ws.send_bytes(LOUD)
        # Audio already generated before the trip may still arrive
        # first — the assertion is that the stop itself arrives
        # promptly after the loud frames, not that it is the very
        # next frame on the wire.
        stopped = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            msg = _recv(ws, timeout_s=10.0)
            if msg["type"] == "stopped":
                stopped = msg
                break
        assert stopped is not None, "no barge-in stop arrived"
        assert stopped["reason"] == "barge_in"


def test_ws_without_engine_is_honest_refusal(tmp_path):
    register_engines(live_voice.UnavailableSTT(),
                     live_voice.UnavailableTTS())
    try:
        assert engines_available() is False
        client = _client(tmp_path)
        with client.websocket_connect("/api/voice/live") as ws:
            hello = _recv(ws)
            assert hello["type"] == "hello"
            assert hello["engine_available"] is False
            assert "No local speech engine" in hello["error"]
            with pytest.raises(AssertionError):
                _recv(ws, timeout_s=5.0)
    finally:
        # Leave the module-global engines unavailable (the default),
        # so no later test inherits the fakes from this file.
        register_engines(live_voice.UnavailableSTT(),
                         live_voice.UnavailableTTS())


def test_ws_without_token_is_refused(tmp_path):
    client = _client(tmp_path)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
            "/api/voice/live",
            headers={"host": "127.0.0.1:8898"}):
        pass
