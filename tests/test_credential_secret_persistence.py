"""CV-4 (critical): the credential card's secret is never stored in
the clear anywhere. After saving, after a failed save, after a chat
turn and after a restart, the secret is in NONE of: the message store
(+ search index), chat history/export, the audit log, card state, any
file in the data folder, a log line, or an error response. Only the
encrypted vault row holds it — as ciphertext."""

import json
import logging
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import audit, github, vault
from test_local_voice import _authed_client

SECRET = "github_pat_PERSISTCANARY0123456789abcdefXYZ"


class _Fake:
    def __init__(self, status=200):
        self.status = status

    def request(self, method, url, headers, payload=None):
        return self.status, {}


@pytest.fixture(autouse=True)
def _gh():
    f = _Fake()
    github.set_fake_transport(f)
    yield f
    github.clear_fake_transport()


def _every_table_as_text(db) -> dict[str, str]:
    """Every table, every column, as text — so a new table that stores
    the secret is caught without anyone listing it."""
    out = {}
    names = [r[0] for r in db.query(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'")]
    for name in names:
        try:
            rows = db.query(f'SELECT * FROM "{name}"')
        except sqlite3.Error:  # virtual / shadow tables
            rows = []
        out[name] = json.dumps([[str(v) for v in tuple(r)] for r in rows])
    return out


def _all_files_text(data_dir: Path) -> dict[str, bytes]:
    return {str(p.relative_to(data_dir)): p.read_bytes()
            for p in data_dir.rglob("*") if p.is_file()}


def _assert_secret_nowhere(c, h, tmp_path, conversation_id=None):
    app = c.app.state
    # 1 + 2: message store + search index + every other table
    for name, text in _every_table_as_text(app.db).items():
        assert SECRET not in text, f"secret in table {name}"
    # 3: audit log
    ev = json.dumps([dict(e) for e in audit.list_events(app.db, limit=500)],
                    default=str)
    assert SECRET not in ev
    # 4: chat history + export surfaces
    assert SECRET not in c.get("/api/conversations", headers=h).text
    if conversation_id:
        assert SECRET not in c.get(
            f"/api/conversations/{conversation_id}", headers=h).text
    # 5: every file in the data folder (db, wal, key file, logs, state)
    for rel, blob in _all_files_text(tmp_path).items():
        assert SECRET.encode() not in blob, f"secret in file {rel}"
    # the vault row holds it only as ciphertext, and it round-trips
    assert vault.get_github_token(app.db, app.settings.data_dir) == SECRET


def _save(c, h, status=200, account="org-pat"):
    return c.post("/api/vault/card-credential", headers=h, json={
        "platform": "github", "account_id": account,
        "credential": SECRET, "kind": "pat"})


def test_secret_in_no_place_after_a_good_save(tmp_path):
    c, h = _authed_client(tmp_path)
    opened = c.post("/api/cards/open", headers=h,
                    json={"kind": "credential"}).json()
    assert _save(c, h).json()["ok"] is True
    _assert_secret_nowhere(c, h, tmp_path, opened["conversation_id"])


def test_secret_in_no_place_after_a_save_that_fails_the_test(tmp_path, _gh):
    _gh.status = 401
    c, h = _authed_client(tmp_path)
    r = _save(c, h)
    assert r.json()["test"]["status"] == "expired"
    assert SECRET not in r.text
    _assert_secret_nowhere(c, h, tmp_path)


def test_secret_in_no_place_after_a_rotate(tmp_path):
    c, h = _authed_client(tmp_path)
    _save(c, h)
    assert _save(c, h).json()["ok"] is True
    _assert_secret_nowhere(c, h, tmp_path)


def test_card_state_cannot_be_made_to_hold_the_secret(tmp_path):
    c, h = _authed_client(tmp_path)
    opened = c.post("/api/cards/open", headers=h,
                    json={"kind": "credential"}).json()
    cid = opened["conversation_id"]
    card = opened["message"]["cards"][0]
    r = c.post(f"/api/conversations/{cid}/cards/{card['id']}/state",
               headers=h,
               json={"patch": {"saved": True, "credential": SECRET,
                               "secret": SECRET}})
    assert r.status_code == 200
    assert SECRET not in r.text
    for name, text in _every_table_as_text(c.app.state.db).items():
        if name == "message_cards":
            assert SECRET not in text


def test_reload_restart_keeps_saved_and_never_the_secret(tmp_path):
    c, h = _authed_client(tmp_path)
    opened = c.post("/api/cards/open", headers=h,
                    json={"kind": "credential"}).json()
    cid = opened["conversation_id"]
    card = opened["message"]["cards"][0]
    _save(c, h)
    r = c.post(f"/api/conversations/{cid}/cards/{card['id']}/state",
               headers=h, json={"patch": {"saved": True}})
    assert r.status_code == 200
    c2, h2 = _authed_client(tmp_path)          # a fresh app = a restart
    conv = c2.get(f"/api/conversations/{cid}", headers=h2)
    assert conv.status_code == 200 and SECRET not in conv.text
    cards = [x for m in conv.json()["messages"]
             for x in (m.get("cards") or [])]
    assert cards and cards[0]["state"].get("saved") is True
    assert not ({"secret", "credential", "token"} & set(cards[0]["state"]))
    _assert_secret_nowhere(c2, h2, tmp_path, cid)


# --- error responses must not echo the body --------------------------------

@pytest.mark.parametrize("body", [
    {"platform": "github", "credential": SECRET},                    # missing field
    {"platform": ["x"], "account_id": "a", "credential": SECRET},    # wrong type
    {"platform": "github", "account_id": {"a": 1}, "credential": SECRET},
    {"account_id": "a", "credential": SECRET},
    {"credential": SECRET},
])
def test_validation_errors_never_echo_the_secret(tmp_path, body):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/vault/card-credential", headers=h, json=body)
    assert r.status_code == 422
    assert SECRET not in r.text
    assert r.json()["detail"], "the error must still say which field"


def test_broken_json_never_echoes_the_secret(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/vault/card-credential", headers=h,
               content=f'{{"credential": "{SECRET}", oops')
    assert r.status_code == 422 and SECRET not in r.text


def test_validation_errors_keep_their_useful_parts(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/vault/card-credential", headers=h,
               json={"platform": "github", "credential": SECRET})
    d = r.json()["detail"][0]
    assert d["loc"][-1] == "account_id" and d["type"] == "missing"
    assert "input" not in d and "ctx" not in d


def test_other_routes_keep_422_with_field_names(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/goals", headers=h, json={"goal": {}})
    assert r.status_code == 422


def test_no_log_line_has_the_secret(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    c, h = _authed_client(tmp_path)
    _save(c, h)
    c.post("/api/vault/card-credential", headers=h,
           json={"platform": "github", "credential": SECRET})
    assert SECRET not in caplog.text
    for rec in caplog.records:
        assert SECRET not in rec.getMessage()
        assert SECRET not in json.dumps(rec.args, default=str)


def test_other_secret_routes_do_not_echo_either(tmp_path):
    """Same leak shape on the sibling vault routes."""
    c, h = _authed_client(tmp_path)
    r = c.post("/api/vault", headers=h,
               json={"site": "example.com", "password": SECRET})
    assert r.status_code == 422 and SECRET not in r.text
    r = c.post("/api/vault/totp", headers=h,
               json={"site": "example.com", "secret": SECRET})
    assert r.status_code == 422 and SECRET not in r.text
