"""Phase 1 (V2) users / invite / login — spec tests.

Standalone: imports only backend.ora_dot.auth_v2, never main/access,
so this lane cannot conflict with the parallel Phase 0 lane.
"""
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.auth_v2 import cli as auth_cli  # noqa: E402
from ora_dot.auth_v2.router import make_router  # noqa: E402
from ora_dot.auth_v2.service import (  # noqa: E402
    AuthError,
    AuthService,
    ValidationError,
)

PW = "correct-horse-10"
PW2 = "another-secret-99"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def svc(tmp_path, clock):
    # Fast argon2 params for tests; one test below checks the real
    # production defaults produce an $argon2id$ hash.
    return AuthService(tmp_path / "ora.sqlite3", now_fn=clock,
                       argon2_time=1, argon2_memory_kib=8192,
                       argon2_parallelism=1)


@pytest.fixture()
def owner(svc):
    return svc.bootstrap_owner("Teji", PW)


def claim_member(svc, owner, name="Member One", pw=PW2):
    invite = svc.create_invite(owner["id"])
    return svc.claim_invite(invite["token"], name, pw, ip="1.2.3.4")


# --- invite ---------------------------------------------------------------

def test_invite_is_128_bit_one_time_24h_and_only_hash_stored(svc, owner, clock):
    invite = svc.create_invite(owner["id"])
    token = invite["token"]
    # 16 random bytes, urlsafe-b64 without padding == 22 chars.
    assert len(token) == 22
    rows = svc._conn().execute(
        "SELECT token_hash, expires_at, used_at FROM auth_v2_invites").fetchall()
    assert len(rows) == 1
    assert token not in rows[0][0] and len(rows[0][0]) == 64  # sha256 hex
    exp = datetime.fromisoformat(rows[0][1])
    assert exp - clock.t == timedelta(hours=24)
    user = svc.claim_invite(token, "Member One", PW2, ip="1.2.3.4")
    assert user["name"] == "Member One" and user["role"] == "member"
    with pytest.raises(AuthError):  # one-time: second claim dead
        svc.claim_invite(token, "Second Person", PW2, ip="5.6.7.8")


def test_invite_expires_after_24h(svc, owner, clock):
    invite = svc.create_invite(owner["id"])
    clock.advance(hours=24, seconds=1)
    with pytest.raises(AuthError):
        svc.claim_invite(invite["token"], "Late Person", PW2, ip="1.2.3.4")


def test_only_owner_creates_invites(svc, owner):
    member = claim_member(svc, owner)
    with pytest.raises(AuthError):
        svc.create_invite(member["id"])


def test_claim_password_min_10_and_name_required(svc, owner):
    invite = svc.create_invite(owner["id"])
    with pytest.raises(ValidationError):
        svc.claim_invite(invite["token"], "Member One", "short", ip="1.2.3.4")
    with pytest.raises(ValidationError):
        svc.claim_invite(invite["token"], "  ", PW2, ip="1.2.3.4")
    # A validation failure must not burn the invite.
    assert svc.claim_invite(invite["token"], "Member One", PW2,
                            ip="1.2.3.4")["name"] == "Member One"


def test_claim_duplicate_name_same_generic_error_and_invite_not_burned(svc, owner):
    claim_member(svc, owner)
    invite = svc.create_invite(owner["id"])
    with pytest.raises(AuthError) as dup:
        svc.claim_invite(invite["token"], "member one", PW2, ip="1.2.3.4")
    with pytest.raises(AuthError) as bad:
        svc.claim_invite("not-a-real-token-0000", "Fresh Name", PW2, ip="9.9.9.9")
    assert str(dup.value) == str(bad.value)  # no enumeration
    assert svc.claim_invite(invite["token"], "Fresh Name", PW2,
                            ip="1.2.3.4")["name"] == "Fresh Name"


def test_password_stored_as_argon2id(tmp_path, clock):
    svc = AuthService(tmp_path / "prod.sqlite3", now_fn=clock)  # real params
    svc.bootstrap_owner("Teji", PW)
    stored = svc._conn().execute(
        "SELECT password_hash FROM auth_v2_users").fetchone()[0]
    assert stored.startswith("$argon2id$")
    assert PW not in stored


# --- login / enumeration / rate limit --------------------------------------

def test_login_same_error_unknown_wrong_password_and_suspended(svc, owner):
    member = claim_member(svc, owner)
    errors = []
    for name, pw in [("Nobody Here", PW2), ("Member One", "wrong-password")]:
        with pytest.raises(AuthError) as e:
            svc.login(name, pw, ip="1.2.3.4")
        errors.append(str(e.value))
    svc.suspend_user(owner["id"], member["id"])
    with pytest.raises(AuthError) as e:
        svc.login("Member One", PW2, ip="1.2.3.4")
    errors.append(str(e.value))
    assert len(set(errors)) == 1


def test_login_rate_limit_5_wrong_locks_15_minutes(svc, owner, clock):
    claim_member(svc, owner)
    for _ in range(5):
        with pytest.raises(AuthError):
            svc.login("Member One", "wrong-password", ip="1.2.3.4")
    with pytest.raises(AuthError):  # even the right password is locked out
        svc.login("Member One", PW2, ip="1.2.3.4")
    clock.advance(minutes=14)
    with pytest.raises(AuthError):
        svc.login("Member One", PW2, ip="1.2.3.4")
    clock.advance(minutes=1, seconds=1)
    assert svc.login("Member One", PW2, ip="1.2.3.4")["user"]["name"] == "Member One"


def test_invite_claim_rate_limit_5_wrong_locks_15_minutes(svc, owner, clock):
    invite = svc.create_invite(owner["id"])
    for i in range(5):
        with pytest.raises(AuthError):
            svc.claim_invite(f"bad-token-{i:012d}", "Member One", PW2, ip="1.2.3.4")
    with pytest.raises(AuthError):  # valid invite, locked IP
        svc.claim_invite(invite["token"], "Member One", PW2, ip="1.2.3.4")
    clock.advance(minutes=15, seconds=1)
    assert svc.claim_invite(invite["token"], "Member One", PW2,
                            ip="1.2.3.4")["name"] == "Member One"


def test_successful_login_clears_failure_counter(svc, owner):
    claim_member(svc, owner)
    for _ in range(4):
        with pytest.raises(AuthError):
            svc.login("Member One", "wrong-password", ip="1.2.3.4")
    svc.login("Member One", PW2, ip="1.2.3.4")
    for _ in range(4):
        with pytest.raises(AuthError):
            svc.login("Member One", "wrong-password", ip="1.2.3.4")
    assert svc.login("Member One", PW2, ip="1.2.3.4")["token"]


# --- sessions ---------------------------------------------------------------

def test_login_rotates_session_old_token_dead(svc, owner):
    claim_member(svc, owner)
    first = svc.login("Member One", PW2, ip="1.2.3.4")
    second = svc.login("Member One", PW2, ip="1.2.3.4",
                       existing_token=first["token"])
    assert second["token"] != first["token"]
    assert svc.verify_session(first["token"]) is None
    assert svc.verify_session(second["token"])["name"] == "Member One"


def test_session_idle_30m_and_absolute_14d(svc, owner, clock):
    claim_member(svc, owner)
    s = svc.login("Member One", PW2, ip="1.2.3.4")
    clock.advance(minutes=29)
    assert svc.verify_session(s["token"]) is not None  # slides idle
    clock.advance(minutes=29)
    assert svc.verify_session(s["token"]) is not None
    clock.advance(minutes=31)
    assert svc.verify_session(s["token"]) is None  # idle dead

    s2 = svc.login("Member One", PW2, ip="1.2.3.4")
    for _ in range(695):  # stay active every 29 min; 695*29m < 14d
        clock.advance(minutes=29)
        assert svc.verify_session(s2["token"]) is not None
    clock.advance(minutes=29)  # past 14 days absolute
    assert svc.verify_session(s2["token"]) is None


def test_suspend_kills_live_session_on_next_verify(svc, owner):
    member = claim_member(svc, owner)
    s = svc.login("Member One", PW2, ip="1.2.3.4")
    assert svc.verify_session(s["token"]) is not None
    svc.suspend_user(owner["id"], member["id"])
    assert svc.verify_session(s["token"]) is None  # DB checked every request
    svc.unsuspend_user(owner["id"], member["id"])
    assert svc.verify_session(s["token"]) is None  # stays revoked
    assert svc.login("Member One", PW2, ip="1.2.3.4")["token"]


def test_sessions_list_and_revoke(svc, owner):
    member = claim_member(svc, owner)
    a = svc.login("Member One", PW2, ip="1.2.3.4", user_agent="phone")
    b = svc.login("Member One", PW2, ip="5.6.7.8", user_agent="laptop")
    listed = svc.list_sessions(member["id"], current_token=a["token"])
    assert len(listed) == 2
    assert [x["current"] for x in listed].count(True) == 1
    assert all("token" not in x and "token_hash" not in x for x in listed)
    other = [x for x in listed if not x["current"]][0]
    svc.revoke_session(member["id"], other["id"])
    assert svc.verify_session(b["token"]) is None
    assert svc.verify_session(a["token"]) is not None
    # A member cannot revoke someone else's session.
    owner_s = svc.login("Teji", PW, ip="1.2.3.4")
    owner_listed = svc.list_sessions(owner["id"])
    with pytest.raises(AuthError):
        svc.revoke_session(member["id"], owner_listed[0]["id"])
    assert svc.verify_session(owner_s["token"]) is not None


def test_logout_revokes_session(svc, owner):
    claim_member(svc, owner)
    s = svc.login("Member One", PW2, ip="1.2.3.4")
    svc.logout(s["token"])
    assert svc.verify_session(s["token"]) is None


# --- password change / reset -------------------------------------------------

def test_password_change_revokes_all_sessions(svc, owner):
    member = claim_member(svc, owner)
    a = svc.login("Member One", PW2, ip="1.2.3.4")
    b = svc.login("Member One", PW2, ip="5.6.7.8")
    with pytest.raises(AuthError):
        svc.change_password(member["id"], "wrong-password", "brand-new-pass-1")
    with pytest.raises(ValidationError):
        svc.change_password(member["id"], PW2, "short")
    svc.change_password(member["id"], PW2, "brand-new-pass-1")
    assert svc.verify_session(a["token"]) is None
    assert svc.verify_session(b["token"]) is None
    with pytest.raises(AuthError):
        svc.login("Member One", PW2, ip="1.2.3.4")
    assert svc.login("Member One", "brand-new-pass-1", ip="1.2.3.4")["token"]


def test_reset_link_30m_one_time_revokes_all_sessions(svc, owner, clock):
    member = claim_member(svc, owner)
    s = svc.login("Member One", PW2, ip="1.2.3.4")
    reset = svc.create_reset_token(owner["id"], member["id"])
    clock.advance(minutes=31)
    with pytest.raises(AuthError):  # expired
        svc.reset_password(reset["token"], "brand-new-pass-1", ip="1.2.3.4")
    reset2 = svc.create_reset_token(owner["id"], member["id"])
    svc.reset_password(reset2["token"], "brand-new-pass-1", ip="1.2.3.4")
    assert svc.verify_session(s["token"]) is None
    with pytest.raises(AuthError):  # one-time
        svc.reset_password(reset2["token"], "another-pass-123", ip="1.2.3.4")
    assert svc.login("Member One", "brand-new-pass-1", ip="1.2.3.4")["token"]


def test_reset_request_never_reveals_whether_user_exists(svc, owner):
    claim_member(svc, owner)
    assert svc.request_password_reset("Member One") == {"ok": True}
    assert svc.request_password_reset("Nobody Here") == {"ok": True}


# --- owner local-console recovery -------------------------------------------

def test_owner_recovery_via_local_console(svc, owner, tmp_path):
    s = svc.login("Teji", PW, ip="1.2.3.4")
    recovered = auth_cli.recover_owner(tmp_path / "ora.sqlite3", "Teji",
                                       "recovered-pass-123")
    assert recovered["role"] == "owner"
    assert svc.verify_session(s["token"]) is None  # all sessions revoked
    with pytest.raises(AuthError):
        svc.login("Teji", PW, ip="1.2.3.4")
    assert svc.login("Teji", "recovered-pass-123", ip="1.2.3.4")["token"]


def test_bootstrap_owner_only_once(svc, owner):
    with pytest.raises(AuthError):
        svc.bootstrap_owner("Second Owner", PW2)


# --- HTTP router --------------------------------------------------------------

@pytest.fixture()
def client(svc, owner):
    app = FastAPI()
    app.include_router(make_router(svc))
    # https base: the Secure session cookie must be sent back, exactly
    # as on the real HTTPS link.
    return TestClient(app, base_url="https://testserver",
                      raise_server_exceptions=False)


def test_http_login_cookie_flags_and_me(client, svc, owner):
    claim_member(svc, owner)
    r = client.post("/auth/login", json={"name": "Member One", "password": PW2})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=1209600" in cookie  # 14 days
    assert client.get("/auth/me").json()["name"] == "Member One"
    # Rotation over HTTP: logging in again kills the previous cookie value.
    old = client.cookies.get("od_user_session")
    client.post("/auth/login", json={"name": "Member One", "password": PW2})
    assert client.cookies.get("od_user_session") != old
    assert svc.verify_session(old) is None


def test_http_login_errors_identical_and_unauthenticated_me_401(client, svc, owner):
    claim_member(svc, owner)
    a = client.post("/auth/login", json={"name": "Nobody", "password": PW2})
    b = client.post("/auth/login",
                    json={"name": "Member One", "password": "wrong-password"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()
    client.cookies.clear()
    assert client.get("/auth/me").status_code == 401


def test_http_invite_claim_and_owner_only_invite(client, svc, owner):
    client.post("/auth/login", json={"name": "Teji", "password": PW})
    r = client.post("/auth/invites", json={})
    assert r.status_code == 200 and r.json()["token"]
    token = r.json()["token"]
    client.cookies.clear()
    r = client.post("/auth/invite/claim",
                    json={"token": token, "name": "Member One", "password": PW2})
    assert r.status_code == 200
    assert client.get("/auth/me").json()["name"] == "Member One"
    # G-leak-proof: member ko owner surface 404 (403 existence leak tha)
    assert client.post("/auth/invites", json={}).status_code == 404


def test_http_sessions_list_revoke_and_suspend(client, svc, owner):
    member = claim_member(svc, owner)
    client.post("/auth/login", json={"name": "Member One", "password": PW2})
    listed = client.get("/auth/sessions").json()["sessions"]
    assert len(listed) == 1 and listed[0]["current"] is True
    svc.suspend_user(owner["id"], member["id"])
    assert client.get("/auth/me").status_code == 401  # dead next request
