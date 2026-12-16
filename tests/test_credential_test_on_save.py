"""CV-1: a credential is TESTED when it is saved. The card says whether
the token works, expired, lacks permission, or the network failed. A
token that fails the test is still saved, flagged, never silently
dropped. The token itself appears in no message, response or audit."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import audit, credential_check, github, vault
from ora_dot.config import Settings
from ora_dot.database import Database
from test_local_voice import _authed_client

SECRET = "github_pat_STUBSECRET0123456789abcdef"


class _Fake:
    def __init__(self, status=200, data=None, boom=None):
        self.status, self.data, self.boom = status, data or {}, boom
        self.calls = []

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url, dict(headers or {})))
        if self.boom:
            raise self.boom
        return self.status, self.data


@pytest.fixture
def fake():
    f = _Fake()
    github.set_fake_transport(f)
    yield f
    github.clear_fake_transport()


def _s(tmp_path):
    return Settings(data_dir=tmp_path, workdir=tmp_path)


# --- unit: credential_check.check -----------------------------------------

def test_github_200_is_works(tmp_path, fake):
    r = credential_check.check("github.com", SECRET, _s(tmp_path))
    assert r["status"] == "works"
    assert "Token works" in r["message"]
    method, url, headers = fake.calls[0]
    assert method == "GET" and url.endswith("/user")
    assert headers["Authorization"] == f"Bearer {SECRET}"


def test_github_401_is_expired(tmp_path, fake):
    fake.status = 401
    r = credential_check.check("github.com", SECRET, _s(tmp_path))
    assert r["status"] == "expired"
    assert "Expired" in r["message"]


def test_github_403_is_permission_insufficient_with_scope_hint(tmp_path, fake):
    fake.status = 403
    r = credential_check.check("github.com", SECRET, _s(tmp_path))
    assert r["status"] == "insufficient"
    assert "Permission insufficient" in r["message"]
    assert "Contents" in r["message"] or "scope" in r["message"].lower()


def test_network_error_is_network(tmp_path, fake):
    fake.boom = ConnectionError("could not reach GitHub: boom")
    r = credential_check.check("github.com", SECRET, _s(tmp_path))
    assert r["status"] == "network"
    assert "Network" in r["message"]


def test_server_error_is_network_not_expired(tmp_path, fake):
    fake.status = 502
    r = credential_check.check("github.com", SECRET, _s(tmp_path))
    assert r["status"] == "network"


def test_unknown_service_is_untested_not_failed(tmp_path, fake):
    r = credential_check.check("example.com", SECRET, _s(tmp_path))
    assert r["status"] == "untested"
    assert fake.calls == []


@pytest.mark.parametrize("status", [200, 401, 403, 502])
def test_token_never_in_message(tmp_path, fake, status):
    fake.status = status
    fake.data = {"message": f"echo {SECRET}"}
    r = credential_check.check("github.com", SECRET, _s(tmp_path))
    assert SECRET not in json.dumps(r)


def test_empty_or_huge_token_is_untested_and_makes_no_call(tmp_path, fake):
    for bad in ("", "   ", "x" * 5000):
        r = credential_check.check("github.com", bad, _s(tmp_path))
        assert r["status"] == "untested"
    assert fake.calls == []


# --- integration: the save endpoint ---------------------------------------

def _save(c, h, platform="github", cred=SECRET):
    return c.post("/api/vault/card-credential", headers=h, json={
        "platform": platform, "account_id": "org-pat",
        "credential": cred})


def test_save_with_working_token_reports_works(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    r = _save(c, h).json()
    assert r["ok"] is True
    assert r["test"]["status"] == "works"
    assert "Token works" in r["test"]["message"]
    assert SECRET not in json.dumps(r)


def test_failing_token_is_still_saved_and_flagged(tmp_path, fake):
    fake.status = 401
    c, h = _authed_client(tmp_path)
    r = _save(c, h).json()
    assert r["ok"] is True
    assert r["test"]["status"] == "expired"
    assert r["test"]["flagged"] is True
    app = c.app.state
    assert vault.get_github_token(app.db, app.settings.data_dir) == SECRET
    row = app.db.query_one(
        "SELECT status FROM credential_status WHERE site = ?",
        ("github.com",))
    assert row["status"] == "expired"


def test_network_failure_still_saves(tmp_path, fake):
    fake.boom = ConnectionError("down")
    c, h = _authed_client(tmp_path)
    r = _save(c, h).json()
    assert r["ok"] is True and r["test"]["status"] == "network"
    assert vault.get_github_token(
        c.app.state.db, c.app.state.settings.data_dir) == SECRET


def test_other_service_saved_untested(tmp_path, fake):
    # Spec change (Teji, CV-5): openai now has a catalog ping, so this
    # test uses a service that is NOT in the catalog. Same intent.
    c, h = _authed_client(tmp_path)
    r = _save(c, h, platform="instagram").json()
    assert r["ok"] is True and r["test"]["status"] == "untested"
    assert fake.calls == []


def test_resave_with_good_token_clears_the_flag(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    fake.status = 401
    _save(c, h)
    fake.status = 200
    r = _save(c, h).json()
    assert r["test"]["status"] == "works" and not r["test"].get("flagged")
    rows = c.app.state.db.query(
        "SELECT status FROM credential_status WHERE site = ?",
        ("github.com",))
    assert [x["status"] for x in rows] == ["works"]


def test_audit_records_status_but_never_the_token(tmp_path, fake):
    fake.status = 403
    c, h = _authed_client(tmp_path)
    _save(c, h)
    ev = json.dumps([dict(e) for e in audit.list_events(c.app.state.db)],
                    default=str)
    assert SECRET not in ev
    assert "insufficient" in ev


def test_bad_input_stores_nothing_and_tests_nothing(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    r = _save(c, h, cred="").json()
    assert r["ok"] is False
    assert fake.calls == []
    assert c.app.state.db.query("SELECT * FROM credential_status") == []


def test_status_row_has_no_secret_column(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    cols = {r[1] for r in db.query("PRAGMA table_info(credential_status)")}
    assert cols
    assert not {"secret", "token", "password", "credential"} & cols
