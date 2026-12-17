"""Tests for Chunk 2 (permanent link): 90-day session cookie, device
list/revoke, brute-force limits on the pairing claim.

Spec (2026-12-15): first pairing, then a 90-day sliding server-side
session cookie with a 1-year absolute cap, device list + revoke,
max 5 devices, brute-force limits, single-use pairing code only for
new devices. Colours/frontend untouched — backend only.

The phone is simulated with a non-loopback Host header, the way a
tunnel presents it (same pattern as test_pairing.py).
"""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import pairing, sessions
from ora_dot.config import Settings
from ora_dot.database import Database

PHONE_HOST = {"host": "phone.tunnel.example"}
PHONE_ORIGIN = {"origin": "https://phone.tunnel.example"}


def _db(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    pairing.setup_owner(db, "Teji", "qwen3:8b")
    pairing.set_pairing_enabled(db, True)
    return db


def _pair(db, name="Teji's phone"):
    code = pairing.create_pairing_code(db)["code"]
    r = pairing.claim_pairing_code(db, code, name)
    assert r["ok"] is True, r
    return r


# --- session lifetime ------------------------------------------------------

def test_session_is_90_days_with_1_year_absolute_cap(tmp_path):
    db = _db(tmp_path)
    device = _pair(db)["device"]
    now = datetime(2026, 12, 16, tzinfo=UTC)
    r = sessions.create_session(db, device["id"], now=now)
    assert r["ok"] is True
    assert r["token"].startswith("ods_")
    s = r["session"]
    assert datetime.fromisoformat(s["expires_at"]) == now + timedelta(days=90)
    assert datetime.fromisoformat(s["absolute_expires_at"]) == (
        now + timedelta(days=365))
    # Plain token never stored.
    row = db.query_one("SELECT token_hash FROM device_sessions")
    assert r["token"] not in row["token_hash"]


def test_session_cookie_kwargs_90_day_httponly():
    kw = sessions.cookie_kwargs(secure=True)
    assert kw["max_age"] == 90 * 24 * 60 * 60
    assert kw["httponly"] is True
    assert kw["samesite"] == "lax"
    assert kw["secure"] is True
    assert kw["path"] == "/"
    assert sessions.cookie_kwargs(secure=False)["secure"] is False


def test_verify_session_slides_only_near_expiry_and_caps_at_absolute(tmp_path):
    db = _db(tmp_path)
    device = _pair(db)["device"]
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    token = sessions.create_session(db, device["id"], now=t0)["token"]

    # Fresh session: verifies, no slide, no cookie refresh needed.
    v = sessions.verify_session(db, token, now=t0 + timedelta(days=1))
    assert v["device_id"] == device["id"]
    assert v["refresh"] is False
    assert datetime.fromisoformat(v["expires_at"]) == t0 + timedelta(days=90)

    # Inside the last 45 days: slides to now+90d, asks for cookie refresh.
    v = sessions.verify_session(db, token, now=t0 + timedelta(days=60))
    assert v["refresh"] is True
    assert datetime.fromisoformat(v["expires_at"]) == t0 + timedelta(days=150)

    # Keep using it: each visit inside the last 45 days slides again.
    for day in (110, 190, 270):
        v = sessions.verify_session(db, token, now=t0 + timedelta(days=day))
        assert v is not None and v["refresh"] is True
    # Slide never passes the 1-year absolute cap.
    v = sessions.verify_session(db, token, now=t0 + timedelta(days=340))
    assert datetime.fromisoformat(v["expires_at"]) == t0 + timedelta(days=365)

    # Past the absolute cap the session is dead, however active it was.
    assert sessions.verify_session(
        db, token, now=t0 + timedelta(days=366)) is None


def test_expired_and_revoked_sessions_do_not_verify(tmp_path):
    db = _db(tmp_path)
    device = _pair(db)["device"]
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    token = sessions.create_session(db, device["id"], now=t0)["token"]
    # 91 idle days: sliding expiry passed.
    assert sessions.verify_session(
        db, token, now=t0 + timedelta(days=91)) is None

    token2 = sessions.create_session(db, device["id"], now=t0)["token"]
    sid = sessions.verify_session(db, token2, now=t0)["session_id"]
    assert sessions.revoke_session(db, sid)["ok"] is True
    assert sessions.verify_session(db, token2, now=t0) is None
    assert sessions.verify_session(db, "ods_nope", now=t0) is None
    assert sessions.verify_session(db, "", now=t0) is None


def test_revoking_device_kills_its_sessions_at_once(tmp_path):
    db = _db(tmp_path)
    device = _pair(db)["device"]
    token = sessions.create_session(db, device["id"])["token"]
    assert sessions.verify_session(db, token) is not None
    assert pairing.revoke_device(db, device["id"])["ok"] is True
    assert sessions.verify_session(db, token) is None


# --- device list / max devices ----------------------------------------------

def test_device_list_shows_sessions_without_secrets(tmp_path):
    db = _db(tmp_path)
    device = _pair(db)["device"]
    sessions.create_session(db, device["id"], user_agent="PhoneBrowser/1")
    listing = sessions.list_device_sessions(db)
    assert len(listing) == 1
    entry = listing[0]
    assert entry["name"] == "Teji's phone"
    assert entry["revoked"] is False
    assert len(entry["sessions"]) == 1
    s = entry["sessions"][0]
    assert s["expires_at"] and s["absolute_expires_at"]
    assert s["user_agent"] == "PhoneBrowser/1"
    assert "token" not in str(entry).lower().replace("token_hash", "x") \
        or "ods_" not in str(entry)
    assert "ods_" not in str(entry) and "odt_" not in str(entry)


def test_max_five_active_devices(tmp_path):
    db = _db(tmp_path)
    for i in range(5):
        _pair(db, name=f"Device {i}")
    code = pairing.create_pairing_code(db)["code"]
    r = pairing.claim_pairing_code(db, code, "Device 6")
    assert r["ok"] is False
    assert "5" in r["error"]
    # Revoking one frees a slot; the same code still works (not consumed
    # by the limit refusal).
    pairing.revoke_device(db, pairing.list_devices(db)[0]["id"])
    assert pairing.claim_pairing_code(db, code, "Device 6")["ok"] is True


def test_claim_errors_do_not_reveal_which_part_failed(tmp_path):
    db = _db(tmp_path)
    code = pairing.create_pairing_code(db)["code"]
    wrong = pairing.claim_pairing_code(db, "ZZZZZZZZ", "Phone")
    assert pairing.claim_pairing_code(db, code, "Phone")["ok"] is True
    reused = pairing.claim_pairing_code(db, code, "Phone 2")
    assert wrong["ok"] is False and reused["ok"] is False
    assert wrong["error"] == reused["error"]


# --- brute-force limits -------------------------------------------------------

def test_claim_rate_limit_per_ip_and_success_clears(tmp_path):
    db = _db(tmp_path)
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    ip = "203.0.113.7"
    for i in range(5):
        assert sessions.claim_rate_status(
            db, ip, now=t0 + timedelta(seconds=i))["allowed"] is True
        sessions.record_claim_attempt(
            db, ip, success=False, now=t0 + timedelta(seconds=i))
    status = sessions.claim_rate_status(db, ip, now=t0 + timedelta(seconds=10))
    assert status["allowed"] is False
    assert status["retry_after_seconds"] > 0
    # Another IP is unaffected; after the lockout window it opens again.
    assert sessions.claim_rate_status(
        db, "198.51.100.9", now=t0)["allowed"] is True
    assert sessions.claim_rate_status(
        db, ip, now=t0 + timedelta(minutes=16))["allowed"] is True
    # A success clears that IP's failure history.
    sessions.record_claim_attempt(db, ip, success=True, now=t0)
    assert sessions.claim_rate_status(db, ip, now=t0)["allowed"] is True


def test_claim_rate_limit_global_backstop(tmp_path):
    db = _db(tmp_path)
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    for i in range(30):
        sessions.record_claim_attempt(
            db, f"203.0.113.{i}", success=False, now=t0)
    status = sessions.claim_rate_status(db, "198.51.100.1", now=t0)
    assert status["allowed"] is False
    assert status["retry_after_seconds"] > 0


# --- middleware: cookie flow ---------------------------------------------------

def _app_client(tmp_path):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from ora_dot.access import DeviceAuthMiddleware

    app = FastAPI()
    app.state.db = _db(tmp_path)
    app.state.settings = Settings(
        data_dir=tmp_path, workdir=tmp_path,
        public_url="https://phone.tunnel.example")
    app.add_middleware(DeviceAuthMiddleware)

    @app.get("/api/ping")
    def ping(request: Request):
        return {"ok": True,
                "actor_device": getattr(request.state, "device", None)}

    return TestClient(app), app


def test_middleware_accepts_session_cookie_and_rejects_revoked(tmp_path):
    client, app = _app_client(tmp_path)
    db = app.state.db
    device = _pair(db)["device"]
    token = sessions.create_session(db, device["id"])["token"]

    r = client.get("/api/ping", headers={**PHONE_HOST,
                                         "cookie": f"od_session={token}"})
    assert r.status_code == 200
    assert r.json()["actor_device"]["name"] == "Teji's phone"

    pairing.revoke_device(db, device["id"])
    r = client.get("/api/ping", headers={**PHONE_HOST,
                                         "cookie": f"od_session={token}"})
    assert r.status_code == 401


def test_middleware_migrates_legacy_device_cookie_to_session(tmp_path):
    # A phone paired before Chunk 2 holds only od_device. It must not be
    # logged out: first request mints a 90-day od_session and clears the
    # legacy cookie.
    client, app = _app_client(tmp_path)
    claim = _pair(app.state.db)
    r = client.get("/api/ping", headers={
        **PHONE_HOST, "cookie": f"od_device={claim['token']}"})
    assert r.status_code == 200
    set_cookie = r.headers.get("set-cookie", "")
    assert "od_session=ods_" in set_cookie
    assert "Max-Age=7776000" in set_cookie
    assert "HttpOnly" in set_cookie


# --- claim route (full app; runs in CI / full tree) ---------------------------

def _full_client(tmp_path):
    import pytest
    try:
        from ora_dot import skills
        from ora_dot.main import create_app
    except ImportError:
        pytest.skip("full app not importable in isolated tree")
    from fastapi.testclient import TestClient
    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(
        data_dir=tmp_path, workdir=tmp_path,
        public_url="https://phone.tunnel.example")
    app.state.skills = skills.load_skills()
    return TestClient(app), app


def _enable_and_code(client):
    r = client.post("/api/setup/owner", json={"name": "Teji"})
    assert r.json()["ok"] is True
    assert client.post("/api/pairing/enable",
                       json={"enabled": True}).json()["ok"] is True
    return client.post("/api/pairing/code").json()["code"]


def test_claim_route_sets_90_day_session_cookie_and_logout_revokes(tmp_path):
    client, app = _full_client(tmp_path)
    code = _enable_and_code(client)
    from fastapi.testclient import TestClient
    phone = TestClient(app, base_url="https://phone.tunnel.example")
    r = phone.post("/api/pairing/claim",
                   json={"code": code, "device_name": "Teji's phone"},
                   headers={**PHONE_HOST, **PHONE_ORIGIN})
    assert r.json()["ok"] is True
    set_cookie = r.headers.get("set-cookie", "")
    assert "od_session=ods_" in set_cookie
    assert "Max-Age=7776000" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Secure" in set_cookie  # https public host
    # Session cookie alone authenticates the phone.
    assert phone.get("/api/audit", headers=PHONE_HOST).status_code == 200
    # Device list (desktop) shows the session with its expiry.
    devices = client.get("/api/pairing/devices").json()["devices"]
    assert devices[0]["sessions"][0]["expires_at"]
    # Logout kills the session at once. Phase 0: a cookie-authenticated
    # POST echoes the od_csrf cookie (set by the claim) as a header.
    r = phone.post("/api/session/logout",
                   headers={**PHONE_HOST, **PHONE_ORIGIN,
                            "x-csrf-token": phone.cookies.get("od_csrf")})
    assert r.json()["ok"] is True
    fresh = TestClient(app)
    cookie = phone.cookies.get("od_session")
    r = fresh.get("/api/audit", headers={
        **PHONE_HOST, "cookie": f"od_session={cookie}"})
    assert r.status_code == 401


def test_claim_route_rate_limits_brute_force(tmp_path):
    client, app = _full_client(tmp_path)
    _enable_and_code(client)
    from fastapi.testclient import TestClient
    attacker = TestClient(app)
    for _ in range(5):
        r = attacker.post("/api/pairing/claim",
                          json={"code": "ZZZZZZZZ", "device_name": "x"},
                          headers={**PHONE_HOST, **PHONE_ORIGIN})
        assert r.json()["ok"] is False
    r = attacker.post("/api/pairing/claim",
                      json={"code": "ZZZZZZZZ", "device_name": "x"},
                      headers={**PHONE_HOST, **PHONE_ORIGIN})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0
