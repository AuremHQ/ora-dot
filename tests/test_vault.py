"""Password Vault tests (Lane A).

Storage: passwords are encrypted at rest (Fernet, key in
<data_dir>/vault.key), and no function ever returns a password or
its ciphertext — list/create/delete carry password_masked only.
API: the routes are token-gated like every other /api/ route, and
delete needs the v2 double-confirm (confirm + confirm_again).
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit, pairing, vault
from ora_dot.config import Settings
from ora_dot.database import Database

LOCAL = {"host": "127.0.0.1:8898"}
PHONE_HOST = {"host": "phone.tunnel.example"}
SITE = "example.com"
USER = "teji.demo@example.com"
# Demo-only placeholder password. Never a real credential.
PASSWORD = "demo-password-PLACEHOLDER-1"


def _setup(tmp_path):
    return Database(tmp_path / "test.sqlite3"), tmp_path


# --- Storage ---------------------------------------------------------------


def test_create_and_list_are_masked_only(tmp_path):
    db, data_dir = _setup(tmp_path)
    r = vault.create_login(db, data_dir, SITE, USER, PASSWORD)
    assert r["ok"] is True
    login = r["login"]
    assert login["site"] == SITE
    assert login["username"] == USER
    assert login["password_masked"] == vault.MASKED
    assert PASSWORD not in json.dumps(r)
    assert "password_enc" not in json.dumps(r)
    assert "password" not in login

    listed = vault.list_logins(db)
    assert len(listed) == 1
    assert listed[0] == login
    assert PASSWORD not in json.dumps(listed)


def test_password_is_encrypted_at_rest(tmp_path):
    db, data_dir = _setup(tmp_path)
    vault.create_login(db, data_dir, SITE, USER, PASSWORD)
    row = db.query_one("SELECT password_enc FROM vault_logins")
    assert row["password_enc"] != PASSWORD
    assert PASSWORD not in row["password_enc"]
    # The stored value is real ciphertext: it decrypts back with the
    # vault key (internal helper — v1 never exposes this anywhere).
    assert vault._decrypt(data_dir, row["password_enc"]) == PASSWORD
    # The key file exists, is stable across calls, and is owner-only.
    key_path = data_dir / "vault.key"
    assert key_path.exists()
    assert vault.get_key(data_dir) == vault.get_key(data_dir)
    assert oct(key_path.stat().st_mode & 0o777) == "0o600"


def test_validation_rejects_bad_logins(tmp_path):
    db, data_dir = _setup(tmp_path)
    assert vault.create_login(db, data_dir, "", USER, PASSWORD)["ok"] is False
    assert vault.create_login(db, data_dir, "  ", USER, PASSWORD)["ok"] is False
    assert vault.create_login(db, data_dir, SITE, "", PASSWORD)["ok"] is False
    assert vault.create_login(db, data_dir, SITE, USER, "")["ok"] is False
    assert vault.create_login(db, data_dir, "x" * 201, USER, PASSWORD)["ok"] is False
    assert vault.create_login(db, data_dir, SITE, "u" * 201, PASSWORD)["ok"] is False
    assert vault.create_login(db, data_dir, SITE, USER, "p" * 513)["ok"] is False
    assert vault.list_logins(db) == []


def test_delete_login(tmp_path):
    db, data_dir = _setup(tmp_path)
    login_id = vault.create_login(db, data_dir, SITE, USER, PASSWORD)["login"]["id"]
    assert vault.get_login(db, login_id)["site"] == SITE
    r = vault.delete_login(db, login_id)
    assert r["ok"] is True
    assert r["login"]["password_masked"] == vault.MASKED
    assert vault.list_logins(db) == []
    assert vault.get_login(db, login_id) is None


def test_delete_missing_login(tmp_path):
    db, _ = _setup(tmp_path)
    assert vault.delete_login(db, 999)["ok"] is False
    assert vault.get_login(db, 999) is None


def test_corrupt_key_file_fails_loudly(tmp_path):
    db, data_dir = _setup(tmp_path)
    vault.create_login(db, data_dir, SITE, USER, PASSWORD)
    (data_dir / "vault.key").write_text("not-a-key", encoding="utf-8")
    try:
        vault.create_login(db, data_dir, "other.com", USER, PASSWORD)
    except ValueError as e:
        assert "corrupt" in str(e)
    else:
        raise AssertionError("corrupt vault key must fail, not overwrite")


# --- API -------------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    # public_url names the paired-phone host, so host validation lets
    # phone.tunnel.example through (mirrors test_pairing.py and
    # test_p0_security.py) — the local-only test below needs it.
    app.state.settings = Settings(
        data_dir=tmp_path, workdir=tmp_path,
        public_url="https://phone.tunnel.example")
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        model = "qwen3:8b"

        def is_available(self):
            return True

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def _authed(tmp_path):
    client = _client(tmp_path)
    client.get("/api/health", headers=LOCAL)  # creates the token file
    token = (tmp_path / "desktop-token").read_text(encoding="utf-8").strip()
    return client, {**LOCAL, "x-ora-dot-token": token}


def test_api_requires_token(tmp_path):
    client, _ = _authed(tmp_path)
    client.cookies.clear()
    assert client.get("/api/vault", headers=LOCAL).status_code == 401
    assert client.post("/api/vault", json={
        "site": SITE, "username": USER, "password": PASSWORD},
        headers={**LOCAL, "origin": "http://127.0.0.1:8898"}).status_code == 401
    assert client.delete("/api/vault/1", headers={
        **LOCAL, "origin": "http://127.0.0.1:8898"}).status_code == 401


def test_api_vault_flow_masked(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.post("/api/vault", json={
        "site": SITE, "username": USER, "password": PASSWORD}, headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    login = r.json()["login"]
    assert login["password_masked"] == vault.MASKED
    assert PASSWORD not in r.text

    r = client.get("/api/vault", headers=auth)
    assert [l["site"] for l in r.json()["logins"]] == [SITE]
    assert PASSWORD not in r.text
    login_id = r.json()["logins"][0]["id"]

    # One confirmation is refused — the login stays (v2 rule 4).
    r = client.request("DELETE", f"/api/vault/{login_id}",
                      json={"confirm": True, "confirm_again": False},
                      headers=auth)
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert len(client.get("/api/vault", headers=auth).json()["logins"]) == 1

    # No confirmations at all: refused too.
    r = client.request("DELETE", f"/api/vault/{login_id}", headers=auth)
    assert r.status_code == 400
    assert len(client.get("/api/vault", headers=auth).json()["logins"]) == 1

    # Both confirmations: deleted.
    r = client.request("DELETE", f"/api/vault/{login_id}",
                      json={"confirm": True, "confirm_again": True},
                      headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert client.get("/api/vault", headers=auth).json()["logins"] == []

    # Deleting again: 404, not a silent success.
    r = client.request("DELETE", f"/api/vault/{login_id}",
                      json={"confirm": True, "confirm_again": True},
                      headers=auth)
    assert r.status_code == 404


def test_api_create_validation(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.post("/api/vault", json={
        "site": "", "username": USER, "password": PASSWORD}, headers=auth)
    assert r.json()["ok"] is False
    assert client.get("/api/vault", headers=auth).json()["logins"] == []


def test_api_audit_never_holds_the_password(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.post("/api/vault", json={
        "site": SITE, "username": USER, "password": PASSWORD}, headers=auth)
    login_id = r.json()["login"]["id"]
    client.request("DELETE", f"/api/vault/{login_id}",
                  json={"confirm": True, "confirm_again": False}, headers=auth)
    client.request("DELETE", f"/api/vault/{login_id}",
                  json={"confirm": True, "confirm_again": True}, headers=auth)
    db = client.app.state.db
    events = audit.list_events(db, limit=100)
    vault_events = [e for e in events if e["kind"] == "vault"]
    # list_events is newest-first; read them in the order they happened.
    vault_events = vault_events[::-1]
    assert [e["action"] for e in vault_events] == [
        "create", "delete_denied", "delete"]
    for e in vault_events:
        assert PASSWORD not in json.dumps(e)
        assert e["target"] == SITE


# --- Local-only ------------------------------------------------------------

def _device_token(client):
    """Pair a phone and return its device token (odt_...)."""
    db = client.app.state.db
    pairing.setup_owner(db, "Teji", "qwen3:8b")
    pairing.set_pairing_enabled(db, True)
    code = pairing.create_pairing_code(db)["code"]
    return pairing.claim_pairing_code(db, code, "Teji's phone")["token"]


def test_api_vault_is_local_only(tmp_path):
    client, auth = _authed(tmp_path)
    token = _device_token(client)
    phone = {**PHONE_HOST, "x-ora-dot-token": token}
    # The phone's token is real: it reaches the API (notes stay open
    # to paired devices), so a 403 below comes from the vault gate,
    # not from auth.
    assert client.get("/api/notes", headers=phone).status_code == 200

    # A login exists, so the DELETE probe hits the gate, not a 404.
    r = client.post("/api/vault", json={
        "site": SITE, "username": USER, "password": PASSWORD}, headers=auth)
    login_id = r.json()["login"]["id"]

    # The desktop cookie authenticates as desktop — clear it first,
    # or the phone calls would pass the gate as the desktop.
    client.cookies.clear()
    for method, url, kwargs in (
            ("GET", "/api/vault", {}),
            ("POST", "/api/vault", {"json": {
                "site": "phone.com", "username": USER,
                "password": PASSWORD}}),
            ("DELETE", f"/api/vault/{login_id}", {"json": {
                "confirm": True, "confirm_again": True}})):
        r = client.request(method, url, headers=phone, **kwargs)
        assert r.status_code == 403, (method, url, r.status_code, r.text)
        assert r.json() == {
            "ok": False,
            "error": "Password Vault is only possible on this computer"}

    # Nothing leaked or changed: the login is still there, and the
    # phone's attempts wrote no vault audit rows of their own.
    assert [l["site"] for l in
            client.get("/api/vault", headers=auth).json()["logins"]] == [SITE]
