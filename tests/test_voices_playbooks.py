"""Phase 6: voices per bot + team playbooks (last MausBot phase).

Per-bot Piper voice (local only, '' = today's language default) and
one-Markdown-file export/import of the whole setup — preview first,
approval (confirm + plan hash) before anything applies, conflicts
never overwrite, secrets never in the file.
"""

import json
import sys
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import bots, local_voice, playbook, scheduler, skills
from ora_dot.config import Settings
from ora_dot.database import Database


def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        model = "qwen3:8b"

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


class FakeTts:
    describe: ClassVar[dict] = {"engine": "fake-tts", "installed": True,
                "local_only": True}

    def __init__(self):
        self.calls = []

    def synthesize(self, text, voice_id):
        self.calls.append((text, voice_id))
        return local_voice.pcm16_to_wav(b"\x00\x00" * 160)


# --- voices per bot --------------------------------------------------------

def test_v24_bot_voice_defaults_empty(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    assert db.query_one(
        "SELECT version FROM schema_migrations WHERE version = 24")
    for bot in bots.list_bots(db):
        assert bot["voice"] == ""  # empty = language default voice


def test_bot_voice_create_update_and_validation(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    ok = bots.create_bot(db, "Narrator", voice="en_GB-alan-medium",
                         skill_names={"general-assistant"})
    assert ok["ok"] is True, ok
    assert ok["bot"]["voice"] == "en_GB-alan-medium"
    upd = bots.update_bot(db, ok["bot"]["id"],
                          voice="hi_IN-pratham-medium")
    assert upd["bot"]["voice"] == "hi_IN-pratham-medium"
    # Clearing back to the default is allowed.
    upd = bots.update_bot(db, ok["bot"]["id"], voice="")
    assert upd["bot"]["voice"] == ""
    # A voice id becomes a filename — traversal / junk refused.
    for bad in ("../etc/passwd", "a/b", "voice name", "x" * 81,
                ".hidden", "en_US-lessac-medium.onnx"):
        r = bots.create_bot(db, "Bad", voice=bad,
                            skill_names={"general-assistant"})
        assert r["ok"] is False, bad


def test_resolve_bot_voice_fallback():
    assert local_voice.resolve_bot_voice(
        "en_GB-alan-medium", "en") == "en_GB-alan-medium"
    assert local_voice.resolve_bot_voice("", "en") == \
        local_voice.REPLY_TO_PIPER_VOICE["en"]
    assert local_voice.resolve_bot_voice(None, "hinglish") == \
        local_voice.REPLY_TO_PIPER_VOICE["hinglish"]


def test_available_voices_scans_downloaded_pairs(tmp_path):
    voices = tmp_path / "voices"
    voices.mkdir()
    (voices / "en_GB-alan-medium.onnx").write_bytes(b"x")
    (voices / "en_GB-alan-medium.onnx.json").write_bytes(b"{}")
    (voices / "half-downloaded.onnx").write_bytes(b"x")  # no config
    assert local_voice.available_voices(tmp_path) == ["en_GB-alan-medium"]
    assert local_voice.available_voices(tmp_path / "nope") == []


def test_api_speak_uses_bot_voice(tmp_path):
    fake = FakeTts()
    registry = local_voice.EngineRegistry(tmp_path, tts=fake)
    local_voice._REGISTRIES[str(tmp_path)] = registry
    client = _client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    bots.update_bot(db, "coder", voice="en_GB-alan-medium")

    r = client.post("/api/voice/speak", json={
        "text": "hello", "reply_language": "en", "bot_id": "coder"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    assert fake.calls[-1] == ("hello", "en_GB-alan-medium")

    # No bot = today's behaviour (language default).
    r = client.post("/api/voice/speak", json={
        "text": "hello", "reply_language": "en"})
    assert fake.calls[-1][1] == local_voice.REPLY_TO_PIPER_VOICE["en"]

    # Unknown bot is refused plainly, never a silent main fallback.
    r = client.post("/api/voice/speak", json={
        "text": "hello", "bot_id": "no-such-bot"})
    assert r.json()["ok"] is False
    assert "bot" in r.json()["error"]


def test_api_voices_lists_downloaded_and_defaults(tmp_path):
    voices = tmp_path / "voices"
    voices.mkdir()
    (voices / "en_GB-alan-medium.onnx").write_bytes(b"x")
    (voices / "en_GB-alan-medium.onnx.json").write_bytes(b"{}")
    client = _client(tmp_path)
    body = client.get("/api/voice/voices").json()
    assert body["voices"] == ["en_GB-alan-medium"]
    assert body["defaults"]["en"] == "en_US-lessac-medium"


def test_api_bot_voice_round_trip(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/bots", json={
        "name": "Narrator", "voice": "en_GB-alan-medium",
        "skills": ["general-assistant"]})
    assert r.status_code == 200, r.text
    assert r.json()["bot"]["voice"] == "en_GB-alan-medium"
    r = client.post("/api/bots", json={
        "name": "Bad", "voice": "../evil", "skills": []})
    assert r.status_code == 400


# --- playbooks -------------------------------------------------------------

def _seeded_db(tmp_path, name="src.sqlite3"):
    db = Database(tmp_path / name)
    bots.update_bot(db, "coder", voice="en_GB-alan-medium")
    scheduler.create_task(
        db, name="Morning brief", instruction="Summarise my day",
        schedule_kind="daily", schedule_value="08:00", bot_id="coder")
    from ora_dot import triggers
    created = triggers.create_trigger(
        db, name="Order hook", instruction="Note the order",
        trigger_kind="webhook", schedule_kind="interval",
        schedule_value="15", bot_id="support",
        event_match={"path": "acme-order"})
    assert created["ok"] is True
    return db, created["webhook_secret"]


def test_export_shape_and_no_secrets(tmp_path):
    db, secret = _seeded_db(tmp_path)
    md = playbook.export_playbook(db, skills.load_skills())
    assert md.startswith("# Dot playbook")
    assert "```json dot-playbook" in md
    assert "Coder" in md and "Morning brief" in md
    assert "en_GB-alan-medium" in md
    # The webhook secret (and its hash) never leaves in the file.
    assert secret not in md
    row = db.query_one(
        "SELECT webhook_secret_hash FROM scheduled_tasks "
        "WHERE trigger_kind = 'webhook'")
    assert row["webhook_secret_hash"] not in md
    # No secret-carrying KEY in the data block (prose may say the
    # word "passwords" while explaining that none travel).
    block = md.split("```json dot-playbook")[1]
    for banned in ('"webhook_secret"', '"password"', '"token_enc"',
                   '"desktop-token"', '"has_webhook_secret"'):
        assert banned not in block


def test_round_trip_preview_then_apply(tmp_path):
    src, _secret = _seeded_db(tmp_path)
    md = playbook.export_playbook(src, skills.load_skills())

    dst = Database(tmp_path / "dst.sqlite3")
    registry = skills.load_skills()
    preview = playbook.preview_import(dst, md, registry)
    assert preview["ok"] is True, preview
    plan = preview["plan"]
    # Seed bots already exist identical (coder differs: voice) —
    # coder is a conflict, never overwritten.
    by_name = {b["name"]: b["action"] for b in plan["bots"]}
    assert by_name["Dot"] == "skip_identical"
    assert by_name["Coder"] == "conflict"
    auto = {a["name"]: a["action"] for a in plan["automations"]}
    assert auto["Morning brief"] == "create"
    assert auto["Order hook"] == "create"
    assert any("disabled" in w.lower() for w in plan["warnings"])

    # Nothing applied by preview alone.
    assert scheduler.list_tasks(dst) == []

    applied = playbook.apply_import(
        dst, md, preview["plan_hash"], registry)
    assert applied["ok"] is True, applied
    tasks = {t["name"]: t for t in scheduler.list_tasks(dst)}
    assert tasks["Morning brief"]["enabled"] is False  # lands disabled
    assert tasks["Morning brief"]["bot_id"] == "coder"
    assert tasks["Order hook"]["enabled"] is False
    # Fresh webhook secret, returned once, different from the source.
    secrets_out = applied["webhook_secrets"]
    assert len(secrets_out) == 1
    assert secrets_out[0]["path"] == "acme-order"
    assert secrets_out[0]["secret"]
    # Coder was NOT overwritten (voice stays the seed default).
    assert bots.get_bot(dst, "coder")["voice"] == ""


def test_apply_creates_new_bots_with_voice(tmp_path):
    src = Database(tmp_path / "src.sqlite3")
    bots.create_bot(src, "Narrator", job="Reads things aloud",
                    voice="en_GB-alan-medium",
                    skills=["general-assistant"],
                    skill_names=set(skills.load_skills()))
    md = playbook.export_playbook(src, skills.load_skills())
    dst = Database(tmp_path / "dst.sqlite3")
    registry = skills.load_skills()
    preview = playbook.preview_import(dst, md, registry)
    applied = playbook.apply_import(
        dst, md, preview["plan_hash"], registry)
    assert applied["ok"] is True, applied
    narrator = [b for b in bots.list_bots(dst)
                if b["name"] == "Narrator"]
    assert len(narrator) == 1
    assert narrator[0]["voice"] == "en_GB-alan-medium"
    assert narrator[0]["job"] == "Reads things aloud"


def test_plan_hash_binds_preview_to_apply(tmp_path):
    src, _ = _seeded_db(tmp_path)
    md = playbook.export_playbook(src, skills.load_skills())
    dst = Database(tmp_path / "dst.sqlite3")
    registry = skills.load_skills()
    preview = playbook.preview_import(dst, md, registry)
    # Tampered file after preview: hash no longer matches.
    tampered = md.replace("Morning brief", "Evening brief")
    r = playbook.apply_import(dst, tampered, preview["plan_hash"],
                              registry)
    assert r["ok"] is False
    assert scheduler.list_tasks(dst) == []
    # Wrong hash outright.
    r = playbook.apply_import(dst, md, "0" * 64, registry)
    assert r["ok"] is False


def test_import_refuses_secret_keys_and_junk(tmp_path):
    dst = Database(tmp_path / "dst.sqlite3")
    registry = skills.load_skills()
    evil = ("# Dot playbook\n\n```json dot-playbook\n"
            + json.dumps({"format": "dot-playbook", "version": 1,
                          "bots": [], "skills": [],
                          "automations": [],
                          "webhook_secret": "hunter2"})
            + "\n```\n")
    assert playbook.preview_import(dst, evil, registry)["ok"] is False
    assert playbook.preview_import(
        dst, "not a playbook", registry)["ok"] is False
    assert playbook.preview_import(
        dst, "# x\n```json dot-playbook\n{bad json\n```\n",
        registry)["ok"] is False
    assert playbook.preview_import(
        dst, "x" * (playbook.MAX_PLAYBOOK_CHARS + 1),
        registry)["ok"] is False


def test_import_skill_missing_or_different_is_reported(tmp_path):
    src, _ = _seeded_db(tmp_path)
    md = playbook.export_playbook(src, skills.load_skills())
    dst = Database(tmp_path / "dst.sqlite3")
    # Registry missing one skill + one altered: both reported,
    # neither written anywhere.
    registry = skills.load_skills()
    del registry["code-write"]
    registry["general-assistant"].description = "Changed locally"
    preview = playbook.preview_import(dst, md, registry)
    assert preview["ok"] is True, preview
    by_name = {s["name"]: s["action"] for s in preview["plan"]["skills"]}
    assert by_name["code-write"] == "missing"
    assert by_name["general-assistant"] == "conflict"
    assert by_name["email-assistant"] == "skip_identical"


def test_api_playbook_export_preview_apply(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/playbook/export")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filename"] == "dot-playbook.md"
    md = body["markdown"]
    assert "dot-playbook" in md

    r = client.post("/api/playbook/preview", json={"markdown": md})
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["ok"] is True

    # Apply without confirm is refused.
    r = client.post("/api/playbook/apply", json={
        "markdown": md, "plan_hash": preview["plan_hash"]})
    assert r.json()["ok"] is False

    r = client.post("/api/playbook/apply", json={
        "markdown": md, "plan_hash": preview["plan_hash"],
        "confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
