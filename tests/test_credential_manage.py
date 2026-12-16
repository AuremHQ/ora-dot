"""CV-3: manage saved credentials. A list with service, name, type,
last used and status (active / labeled / expired) — the secret never in
it. Test now, rotate (re-save), delete (2 confirmations), and the
status rows go away with the credential."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import github, vault
from ora_dot.gates import Gate
from ora_dot.tools import run_tool
from test_local_voice import _authed_client

SECRET = "github_pat_STUBSECRET0123456789abcdef"
NEW = "github_pat_ROTATEDSECRET9876543210zyxw"


class _Fake:
    def __init__(self, status=200, data=None):
        self.status, self.data, self.calls = status, data or {}, []

    def request(self, method, url, headers, payload=None):
        self.calls.append((url, headers.get("Authorization")))
        return self.status, self.data


@pytest.fixture
def fake():
    f = _Fake()
    github.set_fake_transport(f)
    yield f
    github.clear_fake_transport()


def _save(c, h, cred=SECRET, platform="github", account="org-pat",
          kind="pat"):
    return c.post("/api/vault/card-credential", headers=h, json={
        "platform": platform, "account_id": account,
        "credential": cred, "kind": kind}).json()


def _list(c, h):
    r = c.get("/api/vault/credentials", headers=h)
    assert r.status_code == 200
    return r.json()["credentials"]


def test_list_shows_service_name_type_status_and_no_secret(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    _save(c, h)
    rows = _list(c, h)
    assert len(rows) == 1
    row = rows[0]
    assert row["service"] == "github.com"
    assert row["name"] == "org-pat"
    assert row["kind"] == "pat"
    assert row["status"] == "active"
    assert row["last_used_at"] is None
    assert "id" in row
    assert SECRET not in json.dumps(rows)
    assert not {"password", "secret", "token", "credential",
                "password_enc"} & set(row)


@pytest.mark.parametrize("code,want", [(401, "expired"), (403, "labeled"),
                                       (200, "active")])
def test_status_words(tmp_path, fake, code, want):
    fake.status = code
    c, h = _authed_client(tmp_path)
    _save(c, h)
    assert _list(c, h)[0]["status"] == want


def test_network_failure_stays_active(tmp_path, fake):
    fake.status = 502
    c, h = _authed_client(tmp_path)
    _save(c, h)
    assert _list(c, h)[0]["status"] == "active"


def test_unknown_kind_is_dropped_not_stored(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    _save(c, h, kind="<script>alert(1)</script>")
    assert _list(c, h)[0]["kind"] == ""


def test_last_used_is_set_when_a_tool_uses_the_token(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    app = c.app.state
    _save(c, h)
    assert _list(c, h)[0]["last_used_at"] is None
    run_tool(app.db, app.settings, "github_list_repos", {},
             gate=Gate.chat(run_id="r", conversation_id="c"))
    assert _list(c, h)[0]["last_used_at"]


def test_test_now_refreshes_status_and_returns_no_secret(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    fake.status = 401
    _save(c, h)
    login_id = c.get("/api/vault", headers=h).json()["accounts"][0]["id"]
    assert _list(c, h)[0]["status"] == "expired"
    fake.status = 200
    r = c.post(f"/api/vault/{login_id}/test", headers=h)
    assert r.status_code == 200
    assert r.json()["test"]["status"] == "works"
    assert SECRET not in r.text
    assert _list(c, h)[0]["status"] == "active"
    # it was the stored token that was sent
    assert fake.calls[-1][1] == f"Bearer {SECRET}"


def test_test_now_unknown_id_is_404(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    assert c.post("/api/vault/99999/test", headers=h).status_code == 404


def test_rotate_replaces_the_token_and_clears_the_flag(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    fake.status = 401
    _save(c, h)
    fake.status = 200
    r = _save(c, h, cred=NEW)
    assert r["test"]["status"] == "works"
    rows = _list(c, h)
    assert len(rows) == 1 and rows[0]["status"] == "active"
    app = c.app.state
    assert vault.get_github_token(app.db, app.settings.data_dir) == NEW


def test_delete_needs_two_confirmations_and_removes_the_status(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    _save(c, h)
    login_id = c.get("/api/vault", headers=h).json()["accounts"][0]["id"]
    one = c.request("DELETE", f"/api/vault/{login_id}", headers=h,
                    json={"confirm": True})
    assert one.status_code == 400
    assert len(_list(c, h)) == 1
    two = c.request("DELETE", f"/api/vault/{login_id}", headers=h,
                    json={"confirm": True, "confirm_again": True})
    assert two.status_code == 200
    assert _list(c, h) == []
    db = c.app.state.db
    assert db.query("SELECT * FROM credential_status") == []
    assert db.query("SELECT * FROM credential_meta") == []


def test_every_new_route_needs_auth(tmp_path, fake):
    c, _ = _authed_client(tmp_path)
    nohdr = {"host": "127.0.0.1:8898"}
    assert c.get("/api/vault/credentials", headers=nohdr).status_code in (401, 403)
    assert c.post("/api/vault/1/test", headers=nohdr).status_code in (401, 403)


def test_list_is_empty_on_a_fresh_vault(tmp_path):
    c, h = _authed_client(tmp_path)
    assert _list(c, h) == []


def test_other_vault_logins_are_listed_without_a_status(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    app = c.app.state
    vault.create_login(app.db, app.settings.data_dir, "example.com",
                       "me", "pw-not-a-token")
    row = _list(c, h)[0]
    assert row["service"] == "example.com" and row["status"] == "active"
    assert "pw-not-a-token" not in json.dumps(row)
