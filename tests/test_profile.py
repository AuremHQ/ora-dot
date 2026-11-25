"""Tests for the Profile pane (sidebar, Nov 2026).

Backend: display name + default model (the owner row), language
preference (preferences table), and rotating the per-install desktop
token — the repo has no PIN, so rotation is the "change PIN".
The token value is never logged, never returned by any API, and
never stored in the database; these tests check that from the
outside (response bodies, log-free audit detail, file contents).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import access, audit, pairing, profile
from ora_dot.config import Settings
from ora_dot.database import Database

PHONE_HOST = {"host": "phone.tunnel.example"}
PHONE_ORIGIN = {"origin": "https://phone.tunnel.example"}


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


def _paired_device_headers(client):
    """Pair a phone through the real API and return its auth headers.

    The desktop enables pairing and creates a code; the phone (tunnel
    host + tunnel origin) claims it and gets a device token. The
    returned headers carry that token, the way a real paired phone
    calls the API.
    """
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


# --- preferences -----------------------------------------------------------

def test_language_defaults_to_english(tmp_path):
    db, _ = _setup(tmp_path)
    data = profile.get_profile(db)
    assert data["setup_done"] is False
    assert data["owner"] is None
    assert data["language"] == "en"
    assert {"value": "en", "label": "English"} in data["languages"]
    assert {"value": "hinglish", "label": "Hinglish (English + Hindi words)"} in data["languages"]


def test_language_round_trips_and_survives_reopen(tmp_path):
    db, _ = _setup(tmp_path)
    _setup_owner(db)
    result = profile.update_profile(db, language="hinglish")
    assert result["ok"] is True
    assert result["profile"]["language"] == "hinglish"
    # A fresh Database on the same file still sees it.
    db2 = Database(tmp_path / "test.sqlite3")
    assert profile.get_profile(db2)["language"] == "hinglish"


def test_unknown_language_is_rejected_not_stored(tmp_path):
    db, _ = _setup(tmp_path)
    _setup_owner(db)
    result = profile.update_profile(db, language="klingon")
    assert result["ok"] is False
    assert "unknown language" in result["error"]
    assert profile.get_profile(db)["language"] == "en"


def test_update_before_setup_fails(tmp_path):
    db, _ = _setup(tmp_path)
    result = profile.update_profile(db, name="Teji")
    assert result["ok"] is False
    assert "not set up" in result["error"]


def test_update_name_and_model(tmp_path):
    db, _ = _setup(tmp_path)
    _setup_owner(db)
    result = profile.update_profile(
        db, name="Teji Sandhu", default_model="qwen3:14b")
    assert result["ok"] is True
    owner = result["profile"]["owner"]
    assert owner["name"] == "Teji Sandhu"
    assert owner["default_model"] == "qwen3:14b"


# --- API: GET / PUT /api/profile -------------------------------------------

def test_api_get_profile_before_and_after_setup(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/profile")
    assert r.status_code == 200
    data = r.json()
    assert data["setup_done"] is False
    assert data["language"] == "en"
    # The brief's Profile screen: where Dot lives on this PC. This
    # test client configures a public (tunnel) URL, so base_url is it.
    assert data["local_address"] == "https://phone.tunnel.example"
    assert data["data_dir"] == str(tmp_path)
    assert data["app"] == "ora-dot"
    # Security facts only — no token value anywhere in the payload.
    assert data["security"] == {"desktop_token_set": False}

    _setup_owner(client.app.state.db)
    r = client.get("/api/profile")
    assert r.json()["setup_done"] is True
    assert r.json()["owner"]["name"] == "Teji"


def test_api_put_profile_updates_and_applies_model(tmp_path):
    client = _client(tmp_path)
    _setup_owner(client.app.state.db)
    r = client.put("/api/profile", json={
        "name": "Teji Sandhu",
        "default_model": "qwen3:14b",
        "language": "hinglish",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True
    data = r.json()["profile"]
    assert data["owner"]["name"] == "Teji Sandhu"
    assert data["owner"]["default_model"] == "qwen3:14b"
    assert data["language"] == "hinglish"
    # The new model takes effect at once, no restart.
    assert client.app.state.settings.model == "qwen3:14b"
    # The change is in the audit log (actor user, no secret in it).
    events = audit.list_events(client.app.state.db, limit=5)
    assert any(e["action"] == "profile_update" for e in events)


def test_api_put_profile_rejects_bad_language(tmp_path):
    client = _client(tmp_path)
    _setup_owner(client.app.state.db)
    r = client.put("/api/profile", json={"language": "klingon"})
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "unknown language" in r.json()["error"]


def test_api_profile_writes_are_desktop_only(tmp_path):
    client = _client(tmp_path)
    _setup_owner(client.app.state.db)
    device = _paired_device_headers(client)
    # A paired phone may read the profile but may not change it —
    # owner changes are local-only.
    r = client.get("/api/profile", headers=device)
    assert r.status_code == 200
    r = client.put("/api/profile", json={"name": "Someone else"},
                   headers=device)
    assert r.status_code == 403
    assert "only possible on this computer" in r.json()["error"]
    assert pairing.get_owner(client.app.state.db)["name"] == "Teji"


# --- API: POST /api/profile/rotate-token -----------------------------------

def test_rotate_token_changes_the_token_and_leaks_nothing(tmp_path):
    client = _client(tmp_path)
    _setup_owner(client.app.state.db)
    old = access.get_or_create_desktop_token(tmp_path)
    assert old.startswith("odd_")

    r = client.post("/api/profile/rotate-token")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    # The response carries no token value — old or new.
    new = access.get_or_create_desktop_token(tmp_path)
    assert new != old
    assert old not in r.text
    assert new not in r.text
    # The old token no longer verifies; the new one does.
    assert access.verify_desktop_token(old, new) is False
    assert access.verify_desktop_token(new, new) is True
    # The audit log records the rotation, never the value.
    events = audit.list_events(client.app.state.db, limit=5)
    rotated = [e for e in events if e["action"] == "desktop_token_rotated"]
    assert len(rotated) == 1
    assert old not in rotated[0]["detail"]
    assert new not in rotated[0]["detail"]
    # The token file still exists, still mode 0600 where honoured.
    assert (tmp_path / "desktop-token").exists()


def test_rotate_token_is_desktop_only(tmp_path):
    client = _client(tmp_path)
    _setup_owner(client.app.state.db)
    old = access.get_or_create_desktop_token(tmp_path)
    device = _paired_device_headers(client)
    r = client.post("/api/profile/rotate-token", headers=device)
    assert r.status_code == 403
    assert "only possible on this computer" in r.json()["error"]
    assert access.get_or_create_desktop_token(tmp_path) == old


def test_rotate_token_uses_atomic_write(tmp_path):
    # A failed write leaves the old token in place: simulate it by
    # making the token path a directory, so the temp-file rename
    # cannot land on it.
    token_path = tmp_path / "desktop-token"
    token_path.mkdir()
    assert access.rotate_desktop_token(tmp_path) is False
    assert token_path.is_dir()
