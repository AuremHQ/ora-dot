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

from ora_dot import audit, vault
from ora_dot.config import Settings
from ora_dot.database import Database

LOCAL = {"host": "127.0.0.1:8898"}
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
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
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


# --- T11: Secrets (sidebar Secrets + accounts + edit + card-save) --------
# Stub-only credential values. Never real ones.
TOKEN_OLD = "stub-token-OLD-7f3a21"
TOKEN_NEW = "stub-token-NEW-9b21c4"
NEW_PASSWORD = "demo-password-PLACEHOLDER-2"
CARD_SECRET = "stub-card-secret-4d8e19"


def test_do_first_cross_form_readd_rotates(tmp_path):
    """DO-FIRST (T9-wire fix re-review): add @testhandle, re-add as
    testhandle — ONE vault row must remain and the NEW token must win
    for BOTH forms. Before the fix the registry form (@testhandle)
    still returned the OLD token."""
    from ora_dot import social_accounts

    db, data_dir = _setup(tmp_path)
    assert social_accounts.add_account(
        db, data_dir, "instagram", "@testhandle", TOKEN_OLD)["ok"] is True
    assert social_accounts.add_account(
        db, data_dir, "instagram", "testhandle", TOKEN_NEW)["ok"] is True
    assert len(vault.list_logins(db)) == 1
    assert vault.get_social_token(
        db, data_dir, "instagram", "@testhandle") == TOKEN_NEW
    assert vault.get_social_token(
        db, data_dir, "instagram", "testhandle") == TOKEN_NEW


def test_same_form_readd_still_rotates(tmp_path):
    """Same-form re-adds are unaffected by the do-first fix."""
    from ora_dot import social_accounts

    db, data_dir = _setup(tmp_path)
    assert social_accounts.add_account(
        db, data_dir, "instagram", "testhandle", TOKEN_OLD)["ok"] is True
    assert social_accounts.add_account(
        db, data_dir, "instagram", "testhandle", TOKEN_NEW)["ok"] is True
    assert len(vault.list_logins(db)) == 1
    assert vault.get_social_token(
        db, data_dir, "instagram", "testhandle") == TOKEN_NEW


def test_get_and_delete_social_token_match_cross_form(tmp_path):
    db, data_dir = _setup(tmp_path)
    vault.create_login(db, data_dir, "instagram.com", "@testhandle",
                       TOKEN_OLD)
    assert vault.get_social_token(
        db, data_dir, "instagram", "testhandle") == TOKEN_OLD
    assert vault.get_social_token(
        db, data_dir, "instagram", "@testhandle") == TOKEN_OLD
    assert vault.delete_social_token(
        db, "instagram", "testhandle") == 1
    assert vault.list_logins(db) == []


def test_edit_login_updates_password_old_unusable(tmp_path):
    db, data_dir = _setup(tmp_path)
    login_id = vault.create_login(
        db, data_dir, "github.com", USER, PASSWORD)["login"]["id"]
    r = vault.edit_login(db, data_dir, login_id, password=NEW_PASSWORD)
    assert r["ok"] is True
    assert r["login"]["password_masked"] == vault.MASKED
    assert PASSWORD not in json.dumps(r)
    assert NEW_PASSWORD not in json.dumps(r)
    # The OLD value no longer works; the NEW value does.
    assert vault.get_github_token(db, data_dir) == NEW_PASSWORD
    row = db.query_one(
        "SELECT password_enc FROM vault_logins WHERE id = ?",
        (login_id,))
    assert vault._decrypt(data_dir, row["password_enc"]) == NEW_PASSWORD
    # Username edit works too, and does not disturb the secret.
    r = vault.edit_login(db, data_dir, login_id,
                         username="other.demo@example.com")
    assert r["ok"] is True
    assert r["login"]["username"] == "other.demo@example.com"
    assert vault.get_github_token(db, data_dir) == NEW_PASSWORD
    # Validation: missing id, empty password, nothing to change —
    # all refused, and the stored secret is untouched.
    assert vault.edit_login(
        db, data_dir, 999, password=NEW_PASSWORD)["ok"] is False
    assert vault.edit_login(
        db, data_dir, login_id, password="")["ok"] is False
    assert vault.edit_login(db, data_dir, login_id)["ok"] is False
    assert vault.get_github_token(db, data_dir) == NEW_PASSWORD


def test_list_accounts_maps_platform_id_masked(tmp_path):
    db, data_dir = _setup(tmp_path)
    vault.create_login(db, data_dir, "github.com", "octo.demo", PASSWORD)
    vault.create_login(db, data_dir, "instagram.com", "@testhandle",
                       TOKEN_OLD)
    accounts = vault.list_accounts(db)
    assert [(a["platform"], a["account_id"],
             a["password_masked"]) for a in accounts] == [
        ("instagram", "@testhandle", vault.MASKED),
        ("github", "octo.demo", vault.MASKED),
    ]
    blob = json.dumps(accounts)
    assert PASSWORD not in blob
    assert TOKEN_OLD not in blob
    assert "password_enc" not in blob


def test_save_card_credential_rotates_and_stays_masked(tmp_path):
    db, data_dir = _setup(tmp_path)
    r = vault.save_card_credential(db, data_dir, "instagram",
                                   "@testhandle", TOKEN_OLD)
    assert r["ok"] is True
    assert r["account"]["platform"] == "instagram"
    assert r["account"]["account_id"] == "@testhandle"
    assert r["account"]["password_masked"] == vault.MASKED
    assert TOKEN_OLD not in json.dumps(r)
    # Re-saving the same account in the other @ form rotates it.
    r = vault.save_card_credential(db, data_dir, "instagram",
                                   "testhandle", TOKEN_NEW)
    assert r["ok"] is True
    assert len(vault.list_logins(db)) == 1
    assert vault.get_social_token(
        db, data_dir, "instagram", "@testhandle") == TOKEN_NEW
    # Bad input stores nothing anywhere.
    assert vault.save_card_credential(
        db, data_dir, "", "x", TOKEN_NEW)["ok"] is False
    assert vault.save_card_credential(
        db, data_dir, "instagram", "", TOKEN_NEW)["ok"] is False
    assert vault.save_card_credential(
        db, data_dir, "instagram", "x", "")["ok"] is False
    assert len(vault.list_logins(db)) == 1


def test_api_vault_accounts_listed(tmp_path):
    client, auth = _authed(tmp_path)
    client.post("/api/vault", json={
        "site": "github.com", "username": "octo.demo",
        "password": PASSWORD}, headers=auth)
    r = client.get("/api/vault", headers=auth)
    assert r.status_code == 200
    assert r.json()["accounts"] == [{
        "id": r.json()["logins"][0]["id"],
        "platform": "github",
        "account_id": "octo.demo",
        "site": "github.com",
        "password_masked": vault.MASKED,
        "created_at": r.json()["logins"][0]["created_at"],
    }]
    assert PASSWORD not in r.text


def test_api_vault_edit_flow_masked_and_audited(tmp_path):
    client, auth = _authed(tmp_path)
    login_id = client.post("/api/vault", json={
        "site": "github.com", "username": USER,
        "password": PASSWORD}, headers=auth).json()["login"]["id"]
    r = client.request("PUT", f"/api/vault/{login_id}",
                       json={"password": NEW_PASSWORD}, headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["login"]["password_masked"] == vault.MASKED
    assert PASSWORD not in r.text
    assert NEW_PASSWORD not in r.text
    # The stored secret really changed: the API never shows it, so
    # prove it through the vault read path (GitHub token = new).
    assert vault.get_github_token(
        client.app.state.db,
        client.app.state.settings.data_dir) == NEW_PASSWORD
    # Audit: create then edit, platform + id only — never the value,
    # never its length.
    db = client.app.state.db
    events = [e for e in audit.list_events(db, limit=100)
              if e["kind"] == "vault"][::-1]
    assert [e["action"] for e in events] == ["create", "edit"]
    for e in events:
        assert PASSWORD not in json.dumps(e)
        assert NEW_PASSWORD not in json.dumps(e)
        assert e["detail"] == ""
        assert str(len(NEW_PASSWORD)) not in e["detail"]
    assert events[1]["target"] == f"github.com {USER}"
    # Edit of a missing login: 404, not a silent success.
    r = client.request("PUT", "/api/vault/999",
                       json={"password": NEW_PASSWORD}, headers=auth)
    assert r.status_code == 404
    # Edit with no new value: refused, secret untouched.
    r = client.request("PUT", f"/api/vault/{login_id}",
                       json={}, headers=auth)
    assert r.json()["ok"] is False
    assert vault.get_github_token(
        db, client.app.state.settings.data_dir) == NEW_PASSWORD


def test_api_vault_edit_and_card_save_require_token(tmp_path):
    client, _ = _authed(tmp_path)
    client.cookies.clear()
    assert client.request(
        "PUT", "/api/vault/1", json={"password": NEW_PASSWORD},
        headers={**LOCAL, "origin": "http://127.0.0.1:8898"}
    ).status_code == 401
    assert client.post(
        "/api/vault/card-credential",
        json={"platform": "instagram", "account_id": "testhandle",
              "credential": TOKEN_NEW},
        headers={**LOCAL, "origin": "http://127.0.0.1:8898"}
    ).status_code == 401


def test_api_card_credential_flow(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.post("/api/vault/card-credential", json={
        "platform": "instagram", "account_id": "@testhandle",
        "credential": TOKEN_NEW}, headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    account = r.json()["account"]
    assert account["platform"] == "instagram"
    assert account["account_id"] == "@testhandle"
    assert account["password_masked"] == vault.MASKED
    assert TOKEN_NEW not in r.text
    # The credential really landed in the vault, readable by the
    # social read path — and the audit event carries platform + id
    # only, never the value.
    db = client.app.state.db
    assert vault.get_social_token(
        db, client.app.state.settings.data_dir,
        "instagram", "testhandle") == TOKEN_NEW
    events = [e for e in audit.list_events(db, limit=100)
              if e["kind"] == "vault" and e["action"] == "card-save"]
    assert len(events) == 1
    assert events[0]["target"] == "instagram.com @testhandle"
    assert events[0]["detail"] == ""
    assert TOKEN_NEW not in json.dumps(events)


def _insert_awaiting_run(db, url):
    """A browser-agent run awaiting approval, whose last opened page
    is ``url`` — the card-save hook reads the platform from it."""
    steps = json.dumps([{
        "tool": "browser_open", "args": {"url": url},
        "what": f"Opened {url}"}])
    cur = db.execute(
        "INSERT INTO browser_agent_runs (task, status, driver, "
        "steps_json, summary_json, created_at) VALUES (?, "
        "'awaiting_approval', 'playwright', ?, '{}', ?)",
        ("log in and list invoices", steps, audit.now_iso()))
    return cur.lastrowid


def test_api_browser_agent_secret_saves_to_secrets(tmp_path):
    from ora_dot import browser_agent

    client, auth = _authed(tmp_path)
    db = client.app.state.db
    run_id = _insert_awaiting_run(db, "https://github.com/login")
    r = client.post(f"/api/browser-agent/runs/{run_id}/secret", json={
        "name": "password", "value": CARD_SECRET,
        "save_to_secrets": True, "account_id": "octo.demo"},
        headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert CARD_SECRET not in r.text
    # Run-only secret still set (the run can proceed), AND the
    # credential also landed in Secrets under github.com.
    assert browser_agent.run_secrets(run_id) == {"password": CARD_SECRET}
    assert vault.get_github_token(
        db, client.app.state.settings.data_dir) == CARD_SECRET
    assert r.json().get("saved_to_secrets") is True
    events = [e for e in audit.list_events(db, limit=100)
              if e["kind"] == "vault" and e["action"] == "card-save"]
    assert len(events) == 1
    assert events[0]["target"] == "github.com octo.demo"
    assert CARD_SECRET not in json.dumps(
        audit.list_events(db, limit=100))


def test_api_browser_agent_secret_run_only_by_default(tmp_path):
    from ora_dot import browser_agent

    client, auth = _authed(tmp_path)
    db = client.app.state.db
    run_id = _insert_awaiting_run(db, "https://github.com/login")
    r = client.post(f"/api/browser-agent/runs/{run_id}/secret", json={
        "name": "password", "value": CARD_SECRET}, headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    # Run-only: the secret works for the run, nothing lands in the
    # vault, no card-save audit event.
    assert browser_agent.run_secrets(run_id) == {"password": CARD_SECRET}
    assert vault.list_logins(db) == []
    assert [e for e in audit.list_events(db, limit=100)
            if e["kind"] == "vault"] == []
