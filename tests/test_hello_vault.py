"""Windows Hello + vault tests (Dot v2, lane F).

What is proved here:
- A Hello check that fails, is cancelled, or never happens CANNOT
  complete an approval: the action does not execute (a write_file
  approval leaves no file behind).
- Tokens are single-use, scope-bound, and expiring: a vault token
  cannot approve, and a used token cannot approve twice.
- The vault locks until a Hello check passes, and locks again on
  demand; TOTP codes and secure notes never leak their secret/body.
- Recall snapshots are never recorded without opt-in AND a Hello
  check; turning the opt-in off deletes them.
- The one-click wipe needs two confirmations (+ a Hello token when
  hello_approvals is on) and really deletes everything, vault key
  included.
- G39: on Windows the vault key file is DPAPI-wrapped (bound to the
  Windows user), a legacy plaintext key migrates to the wrapped form,
  and a key DPAPI cannot unlock fails loudly. crypt32 is faked here;
  the real DPAPI round-trip needs the PC test plan in the lane report.

The OS prompt itself cannot run on this VM (Linux has no Windows
Hello): the tests inject a fake verifier via app.state.hello_verifier
— the same injection point the routes use — and the real WinRT
mapping is proved separately as a pure function. The live prompt
needs the PC test plan in the lane report.
"""

import json
import sys
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit, dpapi, gates, hello, vault
from ora_dot.config import Settings
from ora_dot.database import Database

LOCAL = {"host": "127.0.0.1:8898"}
SITE = "example.com"
USER = "teji.demo@example.com"
# Demo-only placeholder password. Never a real credential.
PASSWORD = "demo-password-PLACEHOLDER-1"
# RFC 6238 test secret: base32 for ASCII "12345678901234567890".
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
# A short demo TOTP secret (base32 for "Hello!").
DEMO_TOTP_SECRET = "JBSWY3DPEHPK3PXP"


class FakeVerifier:
    """A stand-in for the OS prompt. result: "ok" | "fail" | "cancel"."""

    def __init__(self, result="ok"):
        self.result = result

    def available(self):
        return True

    def available_reason(self):
        return "Fake Hello (tests only)."

    def verify(self, message):
        if self.result == "ok":
            return hello.VerifyResult(True, "verified",
                                      "Fake Hello check passed.")
        if self.result == "cancel":
            return hello.VerifyResult(False, "cancelled",
                                      "Fake Hello check was cancelled.")
        return hello.VerifyResult(False, "failed",
                                  "Fake Hello check failed.")


def _client(tmp_path, verifier=None):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    if verifier is not None:
        app.state.hello_verifier = verifier

    class PlainAdapter:
        model = "qwen3:8b"

        def is_available(self):
            return True

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def _authed(tmp_path, verifier=None):
    client = _client(tmp_path, verifier)
    client.get("/api/health", headers=LOCAL)  # creates the token file
    token = (tmp_path / "desktop-token").read_text(encoding="utf-8").strip()
    return client, {**LOCAL, "x-ora-dot-token": token}


def _verify(client, auth, scope="approval"):
    r = client.post("/api/hello/verify", json={"scope": scope}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    return r.json()["token"]


def _pending_write_approval(db, tmp_path):
    return gates.create_approval(
        db, tool="write_file",
        args={"path": str(tmp_path / "approved.txt"), "content": "done"},
        what="Write approved.txt", why="test", files=[],
        kind="change", source="chat")


# --- verifier + tokens -------------------------------------------------------

def test_status_defaults_off_and_unavailable_on_linux(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.get("/api/hello/status", headers=auth)
    assert r.status_code == 200
    s = r.json()
    assert s["available"] is False  # this VM is Linux: no Hello prompt
    assert "not available" in s["available_reason"]
    assert s["hello_approvals"] is False
    assert s["hello_vault"] is False
    assert s["recall_opt_in"] is False
    assert s["vault_locked"] is False
    assert s["vault_unlocked"] is True


def test_verify_unavailable_returns_503_and_no_token(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.post("/api/hello/verify", json={"scope": "approval"},
                    headers=auth)
    assert r.status_code == 503
    assert r.json()["ok"] is False
    assert "token" not in r.json()


def test_verify_unknown_scope_400(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    r = client.post("/api/hello/verify", json={"scope": "nope"},
                    headers=auth)
    assert r.status_code == 400


def test_verify_fake_ok_issues_token_fake_fail_and_cancel_do_not(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    r = client.post("/api/hello/verify", json={"scope": "approval"},
                    headers=auth)
    assert r.status_code == 200
    assert r.json()["token"]
    assert r.json()["expires_in"] == hello.TOKEN_TTL_SECONDS

    client2, auth2 = _authed(tmp_path / "fail", FakeVerifier("fail"))
    r = client2.post("/api/hello/verify", json={"scope": "approval"},
                     headers=auth2)
    assert r.status_code == 403
    assert "token" not in r.json()

    client3, auth3 = _authed(tmp_path / "cancel", FakeVerifier("cancel"))
    r = client3.post("/api/hello/verify", json={"scope": "approval"},
                     headers=auth3)
    assert r.status_code == 403
    assert "token" not in r.json()


def test_winrt_result_mapping():
    assert hello._map_winrt_result("Verified").ok is True
    for name in ("Canceled", "RetriesExhausted", "DeviceNotPresent",
                 "NotConfiguredForUser", "DisabledByPolicy", "Weird"):
        assert hello._map_winrt_result(name).ok is False, name
    assert hello._map_winrt_result("Canceled").reason == "cancelled"
    assert hello._map_winrt_result("DeviceNotPresent").reason == "unavailable"
    assert hello._map_winrt_result("RetriesExhausted").reason == "failed"


def test_tokens_are_single_use_scope_bound_and_expire():
    store = hello.VerificationStore()
    token = store.issue("approval")
    assert store.consume(token, "vault") is False  # wrong scope
    assert store.consume(token, "approval") is False  # already consumed
    token2 = store.issue("approval")
    assert store.consume(token2, "approval") is True
    assert store.consume(token2, "approval") is False  # used once only
    expired = store.issue("wipe", ttl_seconds=-1)
    assert store.consume(expired, "wipe") is False
    assert store.consume(None, "approval") is False
    assert store.consume("", "approval") is False


# --- approvals gated by Hello -------------------------------------------------

def test_approve_blocked_without_hello_and_runs_with_it(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_HELLO_APPROVALS, True)
    approval = _pending_write_approval(db, tmp_path)
    out = tmp_path / "approved.txt"

    # No token: refused BEFORE execution — the file is not created.
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={}, headers=auth)
    assert r.status_code == 403
    assert r.json()["ok"] is False
    assert not out.exists()
    assert gates.get_approval(db, approval["id"])["status"] == "pending"

    # A vault token cannot approve (wrong scope).
    vault_token = _verify(client, auth, scope="vault")
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={"hello_token": vault_token}, headers=auth)
    assert r.status_code == 403
    assert not out.exists()

    # A real approval token: executes at once.
    token = _verify(client, auth, scope="approval")
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={"hello_token": token}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert out.read_text(encoding="utf-8") == "done"
    assert gates.get_approval(db, approval["id"])["status"] == "executed"


def test_approve_blocked_when_hello_check_fails(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("fail"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_HELLO_APPROVALS, True)
    approval = _pending_write_approval(db, tmp_path)

    r = client.post("/api/hello/verify", json={"scope": "approval"},
                    headers=auth)
    assert r.status_code == 403  # the OS prompt failed: no token
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={}, headers=auth)
    assert r.status_code == 403
    assert not (tmp_path / "approved.txt").exists()
    assert gates.get_approval(db, approval["id"])["status"] == "pending"


def test_approve_blocked_when_hello_unavailable_but_required(tmp_path):
    # Hello switched on (by hand, as on a PC) but this machine has no
    # Hello prompt: every approval fails closed, never silently.
    client, auth = _authed(tmp_path)  # no fake: real Linux verifier
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_HELLO_APPROVALS, True)
    approval = _pending_write_approval(db, tmp_path)
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={}, headers=auth)
    assert r.status_code == 403
    assert not (tmp_path / "approved.txt").exists()


def test_approve_unchanged_when_hello_off(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    approval = _pending_write_approval(db, tmp_path)
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={}, headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert (tmp_path / "approved.txt").read_text(encoding="utf-8") == "done"


def test_delete_approval_needs_hello_on_both_confirmations(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_HELLO_APPROVALS, True)
    approval = gates.create_approval(
        db, tool="delete_file",
        args={"path": str(tmp_path / "gone.txt")},
        what="Delete gone.txt", why="test", files=[],
        kind="delete", source="chat")
    (tmp_path / "gone.txt").write_text("x", encoding="utf-8")

    # First confirmation without a token: refused, still pending.
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={}, headers=auth)
    assert r.status_code == 403
    assert gates.get_approval(db, approval["id"])["status"] == "pending"

    # First confirmation with a token: recorded, not executed.
    token = _verify(client, auth, scope="approval")
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={"hello_token": token}, headers=auth)
    assert r.status_code == 200
    assert gates.get_approval(db, approval["id"])["status"] == "awaiting_second"
    assert (tmp_path / "gone.txt").exists()

    # Second confirmation needs a FRESH token (single-use).
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={"hello_token": token}, headers=auth)
    assert r.status_code == 403
    token2 = _verify(client, auth, scope="approval")
    r = client.post(f"/api/approvals/{approval['id']}/approve",
                    json={"hello_token": token2}, headers=auth)
    assert r.status_code == 200
    assert not (tmp_path / "gone.txt").exists()


# --- settings -----------------------------------------------------------------

def test_settings_enable_refused_while_hello_unavailable(tmp_path):
    client, auth = _authed(tmp_path)  # Linux: no Hello prompt
    r = client.post("/api/hello/settings",
                    json={"hello_approvals": True}, headers=auth)
    assert r.status_code == 503
    assert r.json()["ok"] is False
    r = client.get("/api/hello/status", headers=auth)
    assert r.json()["hello_approvals"] is False


def test_settings_enable_needs_token_when_hello_available(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    # No token: refused.
    r = client.post("/api/hello/settings",
                    json={"hello_approvals": True}, headers=auth)
    assert r.status_code == 403
    # With a settings token: on. One token covers both keys at once.
    token = _verify(client, auth, scope="settings")
    r = client.post("/api/hello/settings",
                    json={"hello_approvals": True, "hello_vault": True,
                          "hello_token": token},
                    headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["hello_approvals"] is True
    assert r.json()["hello_vault"] is True
    # Turning off never needs a token.
    r = client.post("/api/hello/settings",
                    json={"hello_approvals": False}, headers=auth)
    assert r.status_code == 200
    assert r.json()["hello_approvals"] is False


# --- vault lock ----------------------------------------------------------------

def test_vault_locked_until_hello_unlock(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_HELLO_VAULT, True)

    assert client.get("/api/vault", headers=auth).status_code == 423
    r = client.post("/api/vault", json={
        "site": SITE, "username": USER, "password": PASSWORD}, headers=auth)
    assert r.status_code == 423

    # An approval-scope token cannot unlock the vault.
    token = _verify(client, auth, scope="approval")
    r = client.post("/api/vault/unlock", json={"hello_token": token},
                    headers=auth)
    assert r.status_code == 403
    assert client.get("/api/vault", headers=auth).status_code == 423

    # A vault token unlocks; the vault works; locking locks again.
    token = _verify(client, auth, scope="vault")
    r = client.post("/api/vault/unlock", json={"hello_token": token},
                    headers=auth)
    assert r.status_code == 200
    assert r.json()["unlocked"] is True
    r = client.get("/api/vault", headers=auth)
    assert r.status_code == 200
    assert r.json()["logins"] == []
    r = client.post("/api/vault/lock", headers=auth)
    assert r.status_code == 200
    assert client.get("/api/vault", headers=auth).status_code == 423


def test_vault_unlock_noop_when_hello_vault_off(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    r = client.post("/api/vault/unlock", json={}, headers=auth)
    assert r.status_code == 200
    assert r.json()["unlocked"] is True


# --- TOTP -----------------------------------------------------------------------

def test_totp_rfc_vector():
    # RFC 6238, SHA-1, 6 digits: time 59 -> 287082.
    assert vault.compute_totp(RFC_SECRET, at=59)["code"] == "287082"
    assert vault.compute_totp(RFC_SECRET, at=59)["seconds_remaining"] == 1
    assert vault.compute_totp(RFC_SECRET, at=1111111109)["code"] == "081804"
    assert vault.compute_totp(RFC_SECRET, at=1234567890)["code"] == "005924"


def test_totp_flow_never_returns_the_secret(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.post("/api/vault/totp", json={
        "site": SITE, "username": USER, "secret": DEMO_TOTP_SECRET},
        headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    entry = r.json()["totp"]
    assert entry["site"] == SITE
    assert DEMO_TOTP_SECRET not in json.dumps(r.json())

    r = client.get("/api/vault/totp", headers=auth)
    assert [t["site"] for t in r.json()["totp"]] == [SITE]
    assert DEMO_TOTP_SECRET not in r.text
    totp_id = r.json()["totp"][0]["id"]

    r = client.get(f"/api/vault/totp/{totp_id}/code", headers=auth)
    assert r.status_code == 200
    code = r.json()["code"]
    assert len(code) == 6 and code.isdigit()
    assert 1 <= r.json()["seconds_remaining"] <= 30
    assert DEMO_TOTP_SECRET not in r.text
    # The code agrees with the algorithm at the same moment.
    now = time.time()
    assert code in {vault.compute_totp(DEMO_TOTP_SECRET, at=t)["code"]
                    for t in (now - 30, now, now + 30)}
    # The audit log holds the site, never the code.
    events = [e for e in audit.list_events(client.app.state.db, limit=100)
              if e["kind"] == "vault" and e["action"] == "totp_code"]
    assert events and all(code not in json.dumps(e) for e in events)

    # One confirmation is refused (v2 rule 4).
    r = client.request("DELETE", f"/api/vault/totp/{totp_id}",
                       json={"confirm": True, "confirm_again": False},
                       headers=auth)
    assert r.status_code == 400
    assert len(client.get("/api/vault/totp", headers=auth).json()["totp"]) == 1
    # Both confirmations: deleted; again: 404.
    r = client.request("DELETE", f"/api/vault/totp/{totp_id}",
                       json={"confirm": True, "confirm_again": True},
                       headers=auth)
    assert r.status_code == 200
    assert client.get("/api/vault/totp", headers=auth).json()["totp"] == []
    r = client.get(f"/api/vault/totp/{totp_id}/code", headers=auth)
    assert r.status_code == 404


def test_totp_rejects_bad_secrets(tmp_path):
    client, auth = _authed(tmp_path)
    for bad in ("", "not base32!!!", "x" * 300):
        r = client.post("/api/vault/totp", json={
            "site": SITE, "username": USER, "secret": bad}, headers=auth)
        assert r.json()["ok"] is False, bad
    assert client.get("/api/vault/totp", headers=auth).json()["totp"] == []
    # Spaces and lower case are forgiven: the same secret, re-spaced.
    r = client.post("/api/vault/totp", json={
        "site": SITE, "username": USER,
        "secret": "jbsw y3dp ehpk 3pxp"}, headers=auth)
    assert r.json()["ok"] is True


# --- secure notes ----------------------------------------------------------------

def test_secure_notes_flow(tmp_path):
    client, auth = _authed(tmp_path)
    body = "recovery codes: alpha bravo — demo only, never real"
    r = client.post("/api/vault/notes", json={
        "title": "Recovery codes", "body": body}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert body not in json.dumps(r.json())

    r = client.get("/api/vault/notes", headers=auth)
    listed = r.json()["notes"]
    assert [n["title"] for n in listed] == ["Recovery codes"]
    assert body not in r.text  # listings carry titles only
    note_id = listed[0]["id"]

    r = client.get(f"/api/vault/notes/{note_id}", headers=auth)
    assert r.status_code == 200
    assert r.json()["note"]["body"] == body

    # Audit never holds the body.
    events = [e for e in audit.list_events(client.app.state.db, limit=100)
              if e["kind"] == "vault"]
    assert all(body not in json.dumps(e) for e in events)

    # Delete: one confirmation refused, two delete, again 404.
    r = client.request("DELETE", f"/api/vault/notes/{note_id}",
                       json={"confirm": True, "confirm_again": False},
                       headers=auth)
    assert r.status_code == 400
    r = client.request("DELETE", f"/api/vault/notes/{note_id}",
                       json={"confirm": True, "confirm_again": True},
                       headers=auth)
    assert r.status_code == 200
    assert client.get("/api/vault/notes", headers=auth).json()["notes"] == []
    r = client.get(f"/api/vault/notes/{note_id}", headers=auth)
    assert r.status_code == 404


def test_vault_totp_and_notes_are_vault_locked_too(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_HELLO_VAULT, True)
    assert client.get("/api/vault/totp", headers=auth).status_code == 423
    assert client.get("/api/vault/notes", headers=auth).status_code == 423
    token = _verify(client, auth, scope="vault")
    client.post("/api/vault/unlock", json={"hello_token": token},
                headers=auth)
    assert client.get("/api/vault/totp", headers=auth).status_code == 200
    assert client.get("/api/vault/notes", headers=auth).status_code == 200


# --- Recall -----------------------------------------------------------------------

def test_recall_off_records_nothing(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    token = _verify(client, auth, scope="recall")
    r = client.post("/api/recall/snapshots", json={
        "kind": "note", "summary": "test", "content": "secret-content",
        "hello_token": token}, headers=auth)
    assert r.status_code == 400  # opt-in off: refused even with a token
    db = client.app.state.db
    assert db.query_one("SELECT COUNT(*) AS n FROM recall_snapshots")["n"] == 0


def test_recall_needs_opt_in_and_hello_token(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_RECALL_OPT_IN, True)

    # No token: refused, nothing stored.
    r = client.post("/api/recall/snapshots", json={
        "kind": "note", "summary": "test", "content": "secret-content"},
        headers=auth)
    assert r.status_code == 403
    assert db.query_one("SELECT COUNT(*) AS n FROM recall_snapshots")["n"] == 0

    # With a recall token: recorded — list shows the summary, not content.
    token = _verify(client, auth, scope="recall")
    r = client.post("/api/recall/snapshots", json={
        "kind": "note", "summary": "test", "content": "secret-content",
        "hello_token": token}, headers=auth)
    assert r.status_code == 200, r.text
    snap_id = r.json()["snapshot"]["id"]
    assert "secret-content" not in r.text

    r = client.get("/api/recall/snapshots", headers=auth)
    assert r.status_code == 403  # list needs its own fresh token
    token = _verify(client, auth, scope="recall")
    r = client.get("/api/recall/snapshots",
                   headers={**auth, "x-hello-token": token})
    assert r.status_code == 200
    assert [s["summary"] for s in r.json()["snapshots"]] == ["test"]
    assert "secret-content" not in r.text

    # Get: token needed; with one, the content comes back.
    r = client.get(f"/api/recall/snapshots/{snap_id}", headers=auth)
    assert r.status_code == 403
    token = _verify(client, auth, scope="recall")
    r = client.get(f"/api/recall/snapshots/{snap_id}",
                   headers={**auth, "x-hello-token": token})
    assert r.status_code == 200
    assert r.json()["snapshot"]["content"] == "secret-content"

    # Delete: double-confirm + token; one confirmation refused.
    r = client.request("DELETE", f"/api/recall/snapshots/{snap_id}",
                       json={"confirm": True, "confirm_again": False},
                       headers={**auth, "x-hello-token": token})
    assert r.status_code == 400
    token = _verify(client, auth, scope="recall")
    r = client.request("DELETE", f"/api/recall/snapshots/{snap_id}",
                       json={"confirm": True, "confirm_again": True},
                       headers={**auth, "x-hello-token": token})
    assert r.status_code == 200
    assert db.query_one("SELECT COUNT(*) AS n FROM recall_snapshots")["n"] == 0


def test_recall_opt_out_purges_snapshots(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_RECALL_OPT_IN, True)
    token = _verify(client, auth, scope="recall")
    r = client.post("/api/recall/snapshots", json={
        "kind": "note", "summary": "test", "content": "x",
        "hello_token": token}, headers=auth)
    assert r.status_code == 200
    # Turning the opt-in off needs no token — and deletes everything.
    r = client.post("/api/hello/settings",
                    json={"recall_opt_in": False}, headers=auth)
    assert r.status_code == 200
    assert db.query_one("SELECT COUNT(*) AS n FROM recall_snapshots")["n"] == 0


def test_recall_content_is_encrypted_at_rest(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = client.app.state.db
    hello.set_hello_preference(db, hello.PREF_RECALL_OPT_IN, True)
    token = _verify(client, auth, scope="recall")
    client.post("/api/recall/snapshots", json={
        "kind": "note", "summary": "test", "content": "secret-content",
        "hello_token": token}, headers=auth)
    row = db.query_one("SELECT content_enc FROM recall_snapshots")
    assert "secret-content" not in row["content_enc"]


# --- wipe --------------------------------------------------------------------------

def _seed_data(client, auth, tmp_path):
    db = client.app.state.db
    client.post("/api/vault", json={
        "site": SITE, "username": USER, "password": PASSWORD}, headers=auth)
    client.post("/api/vault/notes", json={
        "title": "n", "body": "b"}, headers=auth)
    db.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at) "
        "VALUES ('c1', 'chat', '2026-01-01', '2026-01-01')")
    db.execute(
        "INSERT INTO memory_items (key, kind, content, status, created_at, "
        "updated_at) VALUES ('k', 'fact', 'v', 'approved', '2026-01-01', "
        "'2026-01-01')")
    (tmp_path / "documents").mkdir(exist_ok=True)
    (tmp_path / "documents" / "1.md").write_text("managed doc",
                                                 encoding="utf-8")
    (tmp_path / "exports").mkdir(exist_ok=True)
    (tmp_path / "exports" / "out.txt").write_text("export",
                                                  encoding="utf-8")
    return db


def test_wipe_needs_two_confirmations_and_deletes_everything(tmp_path):
    client, auth = _authed(tmp_path)
    db = _seed_data(client, auth, tmp_path)
    assert (tmp_path / "vault.key").exists()

    r = client.post("/api/data/wipe",
                    json={"confirm": True, "confirm_again": False},
                    headers=auth)
    assert r.status_code == 400
    assert len(client.get("/api/vault", headers=auth).json()["logins"]) == 1

    r = client.post("/api/data/wipe",
                    json={"confirm": True, "confirm_again": True},
                    headers=auth)
    assert r.status_code == 200, r.text
    counts = r.json()["counts"]
    assert counts.get("vault_logins") == 1
    assert counts.get("conversations") == 1
    assert counts.get("memory_items") == 1
    assert r.json()["files_deleted"] >= 3  # vault.key + doc + export
    assert not (tmp_path / "vault.key").exists()
    assert not (tmp_path / "documents" / "1.md").exists()
    assert not (tmp_path / "exports" / "out.txt").exists()
    assert client.get("/api/vault", headers=auth).json()["logins"] == []
    assert client.get("/api/vault/notes", headers=auth).json()["notes"] == []
    assert db.query_one("SELECT COUNT(*) AS n FROM conversations")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM audit_events")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM preferences")["n"] == 0
    # The desktop token survives (the app must still open) and the
    # database still works — a fresh login saves fine afterwards.
    assert (tmp_path / "desktop-token").exists()
    r = client.post("/api/vault", json={
        "site": SITE, "username": USER, "password": PASSWORD}, headers=auth)
    assert r.json()["ok"] is True


def test_wipe_hello_gated_when_approvals_require_hello(tmp_path):
    client, auth = _authed(tmp_path, FakeVerifier("ok"))
    db = _seed_data(client, auth, tmp_path)
    hello.set_hello_preference(db, hello.PREF_HELLO_APPROVALS, True)

    r = client.post("/api/data/wipe",
                    json={"confirm": True, "confirm_again": True},
                    headers=auth)
    assert r.status_code == 403
    assert len(client.get("/api/vault", headers=auth).json()["logins"]) == 1

    token = _verify(client, auth, scope="wipe")
    r = client.post("/api/data/wipe",
                    json={"confirm": True, "confirm_again": True,
                          "hello_token": token},
                    headers=auth)
    assert r.status_code == 200
    assert client.get("/api/vault", headers=auth).json()["logins"] == []


# --- G39: DPAPI wrap for vault.key -------------------------------------------
# crypt32 is faked: a reversible scramble, so these prove the wrap
# layer round-trips and the migration path works without Windows.
# The real CryptProtectData / CryptUnprotectData round-trip needs
# the PC (see the lane report).

_FAKE_MARKER = b"FAKE-DPAPI:"


def _fake_dpapi(monkeypatch, fail_protect=False, fail_unprotect=False):
    monkeypatch.setattr(dpapi, "is_available", lambda: True)

    def fake_protect(data):
        if fail_protect:
            raise dpapi.DPAPIError("fake protect failure")
        return _FAKE_MARKER + bytes(data)[::-1]

    def fake_unprotect(blob):
        if fail_unprotect:
            raise dpapi.DPAPIError("fake unprotect failure")
        assert blob.startswith(_FAKE_MARKER)
        return blob[len(_FAKE_MARKER):][::-1]

    monkeypatch.setattr(dpapi, "_call_protect", fake_protect)
    monkeypatch.setattr(dpapi, "_call_unprotect", fake_unprotect)


def test_dpapi_unavailable_on_linux():
    # No patch: this VM is Linux, so DPAPI really is unavailable.
    assert dpapi.is_available() is False
    assert dpapi.is_wrapped(b"whatever") is False
    with pytest.raises(dpapi.DPAPIError):
        dpapi.protect(b"abc")
    with pytest.raises(dpapi.DPAPIError):
        dpapi.unprotect(b"abc")
    with pytest.raises(dpapi.DPAPIError):
        dpapi.protect(b"")


def test_dpapi_wrap_round_trip_with_fake(monkeypatch):
    _fake_dpapi(monkeypatch)
    wrapped = dpapi.protect(b"abc")
    assert dpapi.is_wrapped(wrapped)
    assert wrapped.startswith(dpapi.MAGIC)
    assert dpapi.unprotect(wrapped) == b"abc"
    assert dpapi.is_wrapped(b"abc") is False
    with pytest.raises(dpapi.DPAPIError):
        dpapi.unprotect(b"abc")  # not wrapped: refuse, never guess


def test_vault_key_wrapped_on_fake_windows(tmp_path, monkeypatch):
    _fake_dpapi(monkeypatch)
    key = vault.get_key(tmp_path)
    raw = (tmp_path / "vault.key").read_bytes()
    assert raw.startswith(dpapi.MAGIC)
    assert key not in raw  # the raw Fernet key is NOT in the file
    assert vault.vault_key_wrapped(tmp_path) is True
    assert oct((tmp_path / "vault.key").stat().st_mode & 0o777) == "0o600"
    assert vault.get_key(tmp_path) == key  # reload round-trips

    # The vault still works end to end on the wrapped key.
    db = Database(tmp_path / "test.sqlite3")
    r = vault.create_login(db, tmp_path, SITE, USER, PASSWORD)
    assert r["ok"] is True
    assert r["login"]["site"] == SITE
    assert [x["site"] for x in vault.list_logins(db)] == [SITE]
    row = db.query_one("SELECT password_enc FROM vault_logins")
    assert vault._decrypt(tmp_path, row["password_enc"]) == PASSWORD


def test_vault_legacy_plaintext_key_migrates(tmp_path, monkeypatch):
    # A pre-G39 vault: plaintext Fernet key + one saved login.
    key = Fernet.generate_key()
    (tmp_path / "vault.key").write_bytes(key)
    db = Database(tmp_path / "test.sqlite3")
    r = vault.create_login(db, tmp_path, SITE, USER, PASSWORD)
    assert r["ok"] is True
    assert vault.vault_key_wrapped(tmp_path) is False

    # First load with DPAPI available migrates the file in place.
    _fake_dpapi(monkeypatch)
    assert vault.get_key(tmp_path) == key
    raw = (tmp_path / "vault.key").read_bytes()
    assert raw.startswith(dpapi.MAGIC)
    assert key not in raw
    assert vault.vault_key_wrapped(tmp_path) is True
    # The login created before the migration still decrypts.
    row = db.query_one("SELECT password_enc FROM vault_logins")
    assert vault._decrypt(tmp_path, row["password_enc"]) == PASSWORD


def test_vault_key_unprotect_failure_fails_loudly(tmp_path, monkeypatch):
    _fake_dpapi(monkeypatch)
    vault.get_key(tmp_path)
    raw_before = (tmp_path / "vault.key").read_bytes()
    # The account changed (or the file moved machines): DPAPI
    # cannot unlock it any more.
    monkeypatch.setattr(
        dpapi, "_call_unprotect",
        lambda blob: (_ for _ in ()).throw(
            dpapi.DPAPIError("fake unprotect failure")))
    with pytest.raises(ValueError, match="DPAPI"):
        vault.get_key(tmp_path)
    # Nothing was overwritten: the wrapped file is intact.
    assert (tmp_path / "vault.key").read_bytes() == raw_before


def test_vault_key_wrap_failure_falls_back_to_plaintext(tmp_path, monkeypatch):
    _fake_dpapi(monkeypatch, fail_protect=True)
    key = vault.get_key(tmp_path)
    raw = (tmp_path / "vault.key").read_bytes()
    assert raw == key  # plaintext fallback: the vault still works
    assert vault.vault_key_wrapped(tmp_path) is False
    db = Database(tmp_path / "test.sqlite3")
    r = vault.create_login(db, tmp_path, SITE, USER, PASSWORD)
    assert r["ok"] is True
    row = db.query_one("SELECT password_enc FROM vault_logins")
    assert vault._decrypt(tmp_path, row["password_enc"]) == PASSWORD


def test_corrupt_key_file_is_not_migrated(tmp_path, monkeypatch):
    # Validate before migrate: a corrupt file must stay exactly as
    # it is, so the owner can still inspect or restore it.
    (tmp_path / "vault.key").write_bytes(b"not-a-key")
    _fake_dpapi(monkeypatch)
    with pytest.raises(ValueError, match="corrupt"):
        vault.get_key(tmp_path)
    assert (tmp_path / "vault.key").read_bytes() == b"not-a-key"


def test_hello_status_reports_dpapi(tmp_path):
    client, auth = _authed(tmp_path)
    r = client.get("/api/hello/status", headers=auth)
    assert r.status_code == 200
    s = r.json()
    assert s["dpapi_available"] is False  # Linux: no DPAPI
    assert s["vault_key_wrapped"] is False
    # Creating a login creates a plaintext key file on Linux; the
    # status still says so honestly.
    db = Database(tmp_path / "test.sqlite3")
    assert vault.create_login(db, tmp_path, SITE, USER, PASSWORD)["ok"] is True
    r = client.get("/api/hello/status", headers=auth)
    assert r.json()["vault_key_wrapped"] is False


def test_regression_totp_seconds_remaining_is_never_zero():
    """Flaked twice in CI: in the last second of a 30 s window
    int(30 - now % 30) was 0, but the contract (and the vault page
    countdown) is 1..30. Frozen time, no flake."""
    import math

    from ora_dot import vault
    for at in (0.0, 0.4, 29.0, 29.01, 29.5, 29.999, 30.0, 59.9, 1_700_000_029.7):
        rem = vault.compute_totp(DEMO_TOTP_SECRET, at=at)["seconds_remaining"]
        assert 1 <= rem <= 30, (at, rem)
        assert rem == math.ceil(30 - (at % 30)) or rem == 30
