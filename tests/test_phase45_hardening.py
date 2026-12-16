"""Phase 5 hardening: brute-force, CSRF, traversal, enumeration,
concurrent quota, API surface."""
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.admin45.hardening import (  # noqa: E402
    GENERIC_LOGIN_ERROR, LoginGuard, PathTraversalError, csrf_ok,
    issue_csrf_token, redact, safe_join, safe_member_name)
from ora_dot.admin45.store import Admin45Store  # noqa: E402


@pytest.fixture()
def store():
    s = Admin45Store(":memory:")
    s.create_user("owner@x.com", "owner", "owner-pass-123")
    return s


def test_brute_force_lockout_generic_and_recovers(store):
    guard = LoginGuard(store, max_failures=5, base_lock_seconds=60)
    for _ in range(5):
        out = guard.attempt("owner@x.com", "wrong-password", "1.2.3.4")
        assert out["ok"] is False and out["error"] == GENERIC_LOGIN_ERROR
    locked = guard.attempt("owner@x.com", "owner-pass-123", "1.2.3.4")
    assert locked["ok"] is False                      # even correct pw
    assert locked["error"] == GENERIC_LOGIN_ERROR      # same message
    assert locked["retry_after"] > 0
    # different IP + account pair still counts account failures
    assert guard.retry_after_seconds("owner@x.com", "9.9.9.9") > 0


def test_success_resets_failures(store):
    guard = LoginGuard(store, max_failures=5)
    for _ in range(4):
        guard.attempt("owner@x.com", "nope-nope-nope", "1.2.3.4")
    assert guard.attempt("owner@x.com", "owner-pass-123", "1.2.3.4")["ok"]
    for _ in range(4):                                 # counter restarted
        guard.attempt("owner@x.com", "nope-nope-nope", "1.2.3.4")
    assert guard.retry_after_seconds("owner@x.com", "1.2.3.4") == 0


def test_enumeration_same_shape_unknown_vs_wrong(store):
    guard = LoginGuard(store)
    unknown = guard.attempt("ghost@x.com", "whatever-123", "1.2.3.4")
    wrong = guard.attempt("owner@x.com", "whatever-123", "5.6.7.8")
    assert unknown["error"] == wrong["error"] == GENERIC_LOGIN_ERROR
    assert set(unknown) == set(wrong)
    assert unknown["ok"] is wrong["ok"] is False


def test_csrf_double_submit():
    token = issue_csrf_token()
    assert csrf_ok(token, token)
    assert not csrf_ok(token, "forged")
    assert not csrf_ok(token, None)
    assert not csrf_ok(None, token)
    assert not csrf_ok("", "")


def test_path_traversal(tmp_path):
    base = tmp_path / "data"
    base.mkdir()
    assert safe_join(base, "a", "b.txt") == (base / "a/b.txt").resolve()
    for bad in ("../secret", "a/../../secret", "/etc/passwd", ".."):
        with pytest.raises(PathTraversalError):
            safe_join(base, bad)
    # symlink escape
    outside = tmp_path / "outside"
    outside.mkdir()
    (base / "link").symlink_to(outside)
    with pytest.raises(PathTraversalError):
        safe_join(base, "link", "evil.txt")
    for bad in ("../x", "/x", "C:/x", "a\\..\\x", "a/../x"):
        with pytest.raises(PathTraversalError):
            safe_member_name(bad)
    assert safe_member_name("db/admin45.sqlite3")


def test_redact_secrets():
    out = redact("login token=abc123 password: hunter2 Bearer xyz.789")
    assert "abc123" not in out and "hunter2" not in out
    assert "xyz.789" not in out and "[REDACTED]" in out


def test_concurrent_quota_never_overshoots(store):
    user = store.create_user("q@x.com", "member", "quota-pass-123")
    user.quota_bytes = 1000
    store.update_user(user)
    results = []

    def worker():
        results.append(store.reserve_quota(user.user_id, 100))

    threads = [threading.Thread(target=worker) for _ in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 10                   # exactly quota
    assert store.get_user(user.user_id).used_bytes == 1000
    assert store.reserve_quota(user.user_id, 1) is False
    store.release_quota(user.user_id, 100)
    assert store.reserve_quota(user.user_id, 100) is True


def test_api_csrf_and_admin_gate():
    fastapi = pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ora_dot.admin45.api import build_admin_router
    from ora_dot.admin45.service import AdminService

    store = Admin45Store(":memory:")
    owner = store.create_user("owner@x.com", "owner", "owner-pass-123")
    member = store.create_user("member@x.com", "member", "member-pass-1")
    actor = {"id": owner.user_id}
    app = FastAPI()
    app.include_router(build_admin_router(
        AdminService(store), lambda req: actor["id"]))
    client = TestClient(app)

    assert client.get("/api/admin45/users").status_code == 200
    # mutation without CSRF header: refused
    r = client.post(f"/api/admin45/users/{member.user_id}/suspend", json={})
    assert r.status_code == 403
    # with matching double-submit: works, session dies
    token = store.create_session(member.user_id)
    client.cookies.set("od_csrf", "tok123")  # wiring: Phase 0 CSRF cookie
    r = client.post(f"/api/admin45/users/{member.user_id}/suspend",
                    json={}, headers={"X-CSRF-Token": "tok123"})
    assert r.status_code == 200 and r.json()["sessions_revoked"] == 1
    assert store.session_valid(token) is None
    # member actor: admin surface closed
    actor["id"] = member.user_id
    assert client.get("/api/admin45/users").status_code == 403
    # enumeration-safe reset request
    actor["id"] = None
    a = client.post("/api/admin45/password-reset-request",
                    json={"email": "owner@x.com"})
    b = client.post("/api/admin45/password-reset-request",
                    json={"email": "ghost@x.com"})
    assert a.json() == b.json() and a.status_code == b.status_code == 200
