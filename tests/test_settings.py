"""Tests for the Settings API (presentation guide spec 12).

GET/PUT /api/settings — the three allow-listed notification
preferences, stored in the preferences table, defaults on. PUT is
desktop-only; unknown keys and non-boolean values are refused with
nothing stored. POST /api/settings/erase-all — the dangerous
setting at the bottom of Settings → Privacy (guide feature 11:
delete-all = type the name): the typed name must be the owner's
display name exactly, one wrong name refuses with nothing deleted,
and the right name wipes the user's content while keeping the
owner, the settings, paired devices, and the audit log.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import pairing
from ora_dot.config import Settings
from ora_dot.database import Database

PHONE_HOST = {"host": "phone.tunnel.example"}
PHONE_ORIGIN = {"origin": "https://phone.tunnel.example"}


def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(
        data_dir=tmp_path, workdir=tmp_path,
        public_url="https://phone.tunnel.example")
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        model = "qwen3:8b"

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def _setup_owner(db):
    result = pairing.setup_owner(db, "Teji", "qwen3:8b")
    assert result["ok"] is True
    return result["owner"]


def _phone_headers(client):
    """Pair a phone through the real API and return its auth headers."""
    r = client.post("/api/pairing/enable", json={"enabled": True})
    assert r.status_code == 200, r.text
    r = client.post("/api/pairing/code")
    assert r.status_code == 200, r.text
    code = r.json()["code"]
    r = client.post("/api/pairing/claim",
                    json={"code": code, "device_name": "Teji's phone"},
                    headers={**PHONE_HOST, **PHONE_ORIGIN})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return {**PHONE_HOST, **PHONE_ORIGIN, "x-ora-dot-token": token}


def _seed_content(db, tmp_path):
    from ora_dot import documents, memory, notes

    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    documents.create_document(db, settings, "Real doc", "hello world")
    notes.create_note(db, "Shopping", "buy milk", "home")
    memory.propose_memory(db, "editor", "preference", "uses vim",
                          approved=True)
    db.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at)"
        " VALUES ('c1', 'chat', '2026-01-01', '2026-01-01')")
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at)"
        " VALUES ('c1', 'user', 'hi', '2026-01-01')")
    db.execute(
        "INSERT INTO approvals (what, kind, tool, status, created_at)"
        " VALUES ('delete x', 'delete', 'delete_file', 'pending',"
        " '2026-01-01')")
    db.execute(
        "INSERT INTO scheduled_tasks (name, instruction, schedule_kind,"
        " schedule_value, enabled, created_at, updated_at)"
        " VALUES ('t', 'do it', 'daily', '09:00', 1, '2026-01-01',"
        " '2026-01-01')")


# --- GET / PUT -------------------------------------------------------------

def test_settings_defaults_are_all_on(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/settings")
    assert r.status_code == 200, r.text
    assert r.json()["settings"] == {
        "notifications_enabled": True,
        "quiet_hours": True,
        "notify_long_tasks": True,
    }


def test_settings_put_persists_and_round_trips(tmp_path):
    client = _client(tmp_path)
    r = client.put("/api/settings", json={"notifications_enabled": False})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["settings"]["notifications_enabled"] is False
    assert r.json()["settings"]["quiet_hours"] is True
    # A fresh read sees the stored value, not the default.
    r = client.get("/api/settings")
    assert r.json()["settings"]["notifications_enabled"] is False


def test_settings_put_rejects_unknown_keys_with_nothing_stored(tmp_path):
    client = _client(tmp_path)
    r = client.put("/api/settings", json={"teleport": True})
    assert r.status_code in (400, 422), r.text
    r = client.get("/api/settings")
    assert r.json()["settings"] == {
        "notifications_enabled": True,
        "quiet_hours": True,
        "notify_long_tasks": True,
    }


def test_settings_put_rejects_non_boolean_values(tmp_path):
    # Pydantic coerces "yes"/1 to bool, so a value it cannot coerce
    # (a list) must be refused — and the stored value stays default.
    client = _client(tmp_path)
    r = client.put("/api/settings", json={"quiet_hours": ["yes"]})
    assert r.status_code in (400, 422), r.text
    r = client.get("/api/settings")
    assert r.json()["settings"]["quiet_hours"] is True


def test_update_app_settings_rejects_bad_types_directly(tmp_path):
    # The module-level guard refuses non-booleans with nothing stored.
    from ora_dot import app_settings

    db = Database(tmp_path / "test.sqlite3")
    result = app_settings.update_app_settings(db, {"quiet_hours": "yes"})
    assert result["ok"] is False
    assert "quiet_hours" in result["error"]
    assert app_settings.get_app_settings(db)["quiet_hours"] is True


def test_settings_put_is_desktop_only(tmp_path):
    client = _client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    _setup_owner(db)
    headers = _phone_headers(client)
    r = client.put("/api/settings", json={"quiet_hours": False},
                   headers=headers)
    assert r.status_code == 403, r.text
    r = client.get("/api/settings")
    assert r.json()["settings"]["quiet_hours"] is True


def test_settings_put_with_no_changes_is_ok(tmp_path):
    client = _client(tmp_path)
    r = client.put("/api/settings", json={})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


# --- erase-all -------------------------------------------------------------

def test_erase_all_wrong_name_refuses_and_deletes_nothing(tmp_path):
    client = _client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    _setup_owner(db)
    _seed_content(db, tmp_path)
    r = client.post("/api/settings/erase-all",
                    json={"confirm_name": "Not Teji"})
    assert r.status_code == 400, r.text
    assert r.json()["ok"] is False
    assert db.query_one("SELECT COUNT(*) AS n FROM documents")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM notes")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM messages")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM approvals")["n"] == 1


def test_erase_all_right_name_wipes_content_keeps_owner_and_audit(tmp_path):
    client = _client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    _setup_owner(db)
    _seed_content(db, tmp_path)
    client.put("/api/settings", json={"quiet_hours": False})
    r = client.post("/api/settings/erase-all",
                    json={"confirm_name": "Teji"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["deleted"]["documents"] == 1
    assert r.json()["deleted"]["messages"] == 1
    for table in ("conversations", "messages", "documents", "notes",
                  "memory_items", "approvals", "scheduled_tasks"):
        assert db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0, table
    # Kept: the owner, the settings, and the audit log (with the erase).
    assert pairing.get_owner(db)["name"] == "Teji"
    r = client.get("/api/settings")
    assert r.json()["settings"]["quiet_hours"] is False
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM audit_events"
        " WHERE action = 'erase_all'")["n"] == 1


def test_erase_all_is_desktop_only(tmp_path):
    client = _client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    _setup_owner(db)
    _seed_content(db, tmp_path)
    headers = _phone_headers(client)
    r = client.post("/api/settings/erase-all",
                    json={"confirm_name": "Teji"}, headers=headers)
    assert r.status_code == 403, r.text
    assert db.query_one("SELECT COUNT(*) AS n FROM documents")["n"] == 1


def test_erase_all_without_owner_refuses(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/settings/erase-all",
                    json={"confirm_name": "Teji"})
    assert r.status_code == 400, r.text
    assert r.json()["ok"] is False
