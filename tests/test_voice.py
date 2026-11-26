"""Tests for the Voice pane API (Lane B, Nov 2026).

Settings (three separate fields), last-reply, and the barge-in
engine status. No Ollama, no mic, no speaker — the read-aloud and
push-to-talk paths run in the browser; the backend only stores the
settings and reports the real engine state.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import voice_settings
from ora_dot.config import Settings
from ora_dot.database import Database


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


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
    """Client + headers that prove the desktop token, like a real
    loopback browser (mirrors test_p0_security._authed_headers)."""
    client = _client(tmp_path)
    client.get("/api/health", headers={"host": "127.0.0.1:8898"})
    token = (tmp_path / "desktop-token").read_text(
        encoding="utf-8").strip()
    return client, {"host": "127.0.0.1:8898", "x-ora-dot-token": token}


# --- storage + validation -----------------------------------------------

def test_settings_defaults(tmp_path):
    db, _ = _setup(tmp_path)
    assert voice_settings.get_voice_settings(db) == {
        "asr_language": "en-IN", "reply_language": "en", "voice": ""}


def test_settings_update_persists_and_is_partial(tmp_path):
    db, _ = _setup(tmp_path)
    r = voice_settings.update_voice_settings(
        db, asr_language="hi-IN", reply_language="hinglish")
    assert r["ok"] is True
    assert r["changed"] == ["asr_language", "reply_language"]
    assert voice_settings.get_voice_settings(db) == {
        "asr_language": "hi-IN", "reply_language": "hinglish", "voice": ""}
    # A partial update touches only the field given.
    r = voice_settings.update_voice_settings(db, voice="Google हिन्दी")
    assert r["ok"] is True
    assert r["changed"] == ["voice"]
    assert voice_settings.get_voice_settings(db) == {
        "asr_language": "hi-IN", "reply_language": "hinglish",
        "voice": "Google हिन्दी"}


def test_settings_reject_bad_values_without_clobbering(tmp_path):
    db, _ = _setup(tmp_path)
    voice_settings.update_voice_settings(
        db, asr_language="hi-IN", reply_language="hi", voice="Some Voice")
    before = voice_settings.get_voice_settings(db)
    # Each setting is validated on its own — a bad ASR language is an
    # error, and the stored values stay exactly as they were.
    assert voice_settings.update_voice_settings(
        db, asr_language="xx-YY")["ok"] is False
    assert voice_settings.update_voice_settings(
        db, reply_language="klingon")["ok"] is False
    assert voice_settings.update_voice_settings(
        db, voice="x" * 201)["ok"] is False
    assert voice_settings.get_voice_settings(db) == before


def test_settings_update_with_nothing_to_change_is_ok(tmp_path):
    db, _ = _setup(tmp_path)
    r = voice_settings.update_voice_settings(db)
    assert r["ok"] is True
    assert r["changed"] == []
    assert r["settings"] == voice_settings.DEFAULTS


# --- API ------------------------------------------------------------------

def test_api_settings_get_put_roundtrip(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/voice/settings")
    assert r.status_code == 200
    assert r.json()["settings"] == {
        "asr_language": "en-IN", "reply_language": "en", "voice": ""}
    r = client.put("/api/voice/settings", json={
        "asr_language": "pa-IN", "reply_language": "hinglish",
        "voice": "Microsoft Harjeet"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["settings"]["asr_language"] == "pa-IN"
    r = client.get("/api/voice/settings")
    assert r.json()["settings"]["voice"] == "Microsoft Harjeet"


def test_api_settings_bad_value_is_error_not_silent(tmp_path):
    client = _client(tmp_path)
    r = client.put("/api/voice/settings", json={"asr_language": "fr-FR"})
    assert r.json()["ok"] is False
    assert "asr_language" in r.json()["error"]
    # The stored default is untouched.
    assert client.get("/api/voice/settings").json()["settings"][
        "asr_language"] == "en-IN"


def test_api_settings_change_is_audited(tmp_path):
    from ora_dot import audit

    client = _client(tmp_path)
    client.put("/api/voice/settings", json={"reply_language": "hi"})
    db = Database(tmp_path / "test.sqlite3")
    events = audit.list_events(db, limit=5)
    voice_events = [e for e in events if e["kind"] == "voice"]
    assert len(voice_events) == 1
    assert voice_events[0]["action"] == "settings"
    assert "reply_language" in voice_events[0]["target"]


def test_api_voice_routes_need_token(tmp_path):
    client, auth = _authed_client(tmp_path)
    unauth = {"host": "127.0.0.1:8898"}
    unauth_put = {"host": "127.0.0.1:8898",
                  "origin": "http://127.0.0.1:8898"}
    # No token: 401 on every voice route. (The PUT carries a
    # same-origin Origin so the refusal comes from the token check,
    # not the Origin check — same as test_p0_security.)
    for method, path in (
            ("GET", "/api/voice/settings"),
            ("PUT", "/api/voice/settings"),
            ("GET", "/api/voice/barge-in"),
            ("GET", "/api/voice/last-reply")):
        headers = unauth_put if method == "PUT" else unauth
        kwargs: dict = {"headers": headers}
        if method == "PUT":
            kwargs["json"] = {}
        r = getattr(client, method.lower())(path, **kwargs)
        assert r.status_code == 401, (method, path, r.status_code)
    # With the desktop token: never 401.
    for method, path in (
            ("GET", "/api/voice/settings"),
            ("PUT", "/api/voice/settings"),
            ("GET", "/api/voice/barge-in"),
            ("GET", "/api/voice/last-reply")):
        kwargs = {"headers": auth}
        if method == "PUT":
            kwargs["json"] = {}
        r = getattr(client, method.lower())(path, **kwargs)
        assert r.status_code != 401, (method, path, r.status_code)


def test_api_last_reply_null_then_latest(tmp_path):
    client = _client(tmp_path)
    assert client.get("/api/voice/last-reply").json() == {
        "reply": None, "conversation_id": None}
    db = Database(tmp_path / "test.sqlite3")
    db.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at) "
        "VALUES ('c1', 't', '2026-11-25T00:00:00', '2026-11-25T00:00:00')")
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) "
        "VALUES ('c1', 'user', 'hello', '2026-11-25T00:00:00')")
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) "
        "VALUES ('c1', 'assistant', 'first reply', '2026-11-25T00:01:00')")
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) "
        "VALUES ('c1', 'assistant', 'latest reply', '2026-11-25T00:02:00')")
    r = client.get("/api/voice/last-reply")
    assert r.json() == {"reply": "latest reply", "conversation_id": "c1"}


def test_api_barge_in_is_honest_about_live_mic(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/voice/barge-in")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["state"] == "idle"
    # The engine is real; the live path is not — both must be stated.
    assert body["live_mic"] is False
    assert body["live_conversation"] is False
    assert "not wired yet" in body["note"]
    # Gate params are the calibrated PC values from voice.py.
    assert body["gate"]["margin_db"] == 6.0
    assert body["gate"]["consecutive_frames"] == 2
    assert body["gate"]["echo_gain"] == 0.0388
    # Measured decision latency on synthetic audio: the onset ->
    # stop-issued number, with the 200 ms target it is judged against.
    latency = body["latency"]
    assert latency["target_ms"] == 200
    assert latency["onset_to_stop_ms"] < 200
    assert latency["target_met_decision_only"] is True
    assert latency["frames_to_trip"] == 2
