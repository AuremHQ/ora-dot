"""Phase 0 security foundation (multi-user v2, 2026-12-16).

The hole this pins shut: the Host header alone used to make a caller
"the desktop". A remote caller sending ``Host: localhost`` got the
app shell AND the desktop-token cookie; ``Host: testserver`` got full
desktop auth on every API route. Host is a routing hint a client
chooses — it is never proof of who the caller is.

Phase 0 rules proven here:
1. Forged Host (localhost / 127.0.0.1 / testserver) from a non-local
   peer, or through a proxy/tunnel (forwarded headers), gets nothing:
   no app, no desktop cookie, 401 on the API.
2. The real desktop still works: a loopback peer on a loopback Host
   bootstraps the desktop cookie; a header token works from anywhere
   the Host allowlist permits.
3. No session, no data: an unpaired caller on the public host gets
   401 on the API and only the pairing page elsewhere.
4. Origin check on every state-changing request that relies on a
   cookie (desktop, session or device) — foreign/missing Origin is
   403 even with a valid session. Header-token clients are exempt
   (a cross-origin page cannot set that header without a preflight
   this app never grants).
5. CSRF double-submit token on cookie-authenticated state-changing
   requests: the server sets an ``od_csrf`` cookie (SameSite=Lax,
   Secure on HTTPS, readable by the app's own JS), and the request
   must echo it in ``x-csrf-token``. Same-origin Origin alone is
   not enough.
6. HTTPS session cookies carry Secure + HttpOnly + SameSite; plain
   HTTP loopback cookies do not claim Secure (the browser would
   drop them) but stay HttpOnly + SameSite.
7. Login/invite rate-limit foundation: one generic limiter with
   separate buckets (login, invite, pairing claim), hashed keys
   only — no raw IP, account name or code is stored.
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
LOCAL_HOST = {"host": "127.0.0.1:8898"}
REMOTE = ("203.0.113.77", 44444)


def _db(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    pairing.setup_owner(db, "Owner", "qwen3:8b")
    pairing.set_pairing_enabled(db, True)
    return db


def _app(tmp_path):
    from fastapi import FastAPI, Request
    from ora_dot.access import DeviceAuthMiddleware

    app = FastAPI()
    app.state.db = _db(tmp_path)
    app.state.settings = Settings(
        data_dir=tmp_path, workdir=tmp_path,
        public_url="https://phone.tunnel.example")
    app.add_middleware(DeviceAuthMiddleware)

    @app.get("/")
    def root(request: Request):
        return {"app": True,
                "auth": getattr(request.state, "auth_kind", None)}

    @app.get("/api/ping")
    def ping(request: Request):
        return {"ok": True,
                "auth": getattr(request.state, "auth_kind", None)}

    @app.post("/api/ping")
    def ping_post(request: Request):
        return {"ok": True,
                "auth": getattr(request.state, "auth_kind", None)}

    return app


def _client(app, peer=None):
    from fastapi.testclient import TestClient
    if peer is None:
        return TestClient(app)
    return TestClient(app, client=peer)


def _session_cookie(app):
    db = app.state.db
    code = pairing.create_pairing_code(db)["code"]
    claim = pairing.claim_pairing_code(db, code, "phone")
    token = sessions.create_session(db, claim["device"]["id"])["token"]
    return f"od_session={token}"


# --- 1. forged Host ---------------------------------------------------------

def test_forged_loopback_host_from_remote_peer_gets_nothing(tmp_path):
    app = _app(tmp_path)
    attacker = _client(app, peer=REMOTE)
    for host in ("127.0.0.1:8898", "localhost:8898", "[::1]:8898"):
        r = attacker.get("/", headers={"host": host})
        assert "od_desktop" not in r.headers.get("set-cookie", ""), host
        assert '"app":true' not in r.text.replace(" ", ""), host
        r = attacker.get("/api/ping", headers={"host": host})
        assert r.status_code == 401, (host, r.status_code)


def test_forged_testserver_host_from_remote_peer_gets_nothing(tmp_path):
    app = _app(tmp_path)
    attacker = _client(app, peer=REMOTE)
    r = attacker.get("/api/ping", headers={"host": "testserver"})
    assert r.status_code in (401, 403)
    r = attacker.post("/api/ping", headers={"host": "testserver"})
    assert r.status_code in (401, 403)


def test_forged_loopback_host_through_tunnel_gets_nothing(tmp_path):
    # Behind the tunnel the TCP peer IS loopback; the forwarded
    # headers are what prove the caller is remote. A forged
    # Host: localhost on that path must not mint a desktop cookie.
    app = _app(tmp_path)
    attacker = _client(app, peer=("127.0.0.1", 44444))
    for fwd in ({"cf-connecting-ip": "203.0.113.77"},
                {"x-forwarded-for": "203.0.113.77"}):
        r = attacker.get("/", headers={**LOCAL_HOST, **fwd})
        assert "od_desktop" not in r.headers.get("set-cookie", ""), fwd
        assert '"app":true' not in r.text.replace(" ", ""), fwd
        r = attacker.get("/api/ping", headers={**LOCAL_HOST, **fwd})
        assert r.status_code == 401, (fwd, r.status_code)


def test_real_desktop_loopback_peer_still_bootstraps(tmp_path):
    app = _app(tmp_path)
    desktop = _client(app, peer=("127.0.0.1", 44444))
    r = desktop.get("/", headers=LOCAL_HOST)
    assert r.status_code == 200
    assert "od_desktop" in r.headers.get("set-cookie", "")
    # The cookie jar now authenticates the API.
    assert desktop.get("/api/ping", headers=LOCAL_HOST).status_code == 200


# --- 3. no session, no data -------------------------------------------------

def test_no_session_no_data_on_public_host(tmp_path):
    app = _app(tmp_path)
    stranger = _client(app, peer=REMOTE)
    assert stranger.get("/api/ping", headers=PHONE_HOST).status_code == 401
    r = stranger.get("/", headers=PHONE_HOST)
    assert '"app":true' not in r.text.replace(" ", "")
    # A made-up session cookie is no session.
    r = stranger.get("/api/ping", headers={
        **PHONE_HOST, "cookie": "od_session=ods_forged"})
    assert r.status_code == 401


# --- 4+5. Origin + CSRF token on cookie-authenticated POSTs -----------------

def test_cookie_post_needs_allowed_origin_and_csrf_token(tmp_path):
    app = _app(tmp_path)
    phone = _client(app, peer=REMOTE)
    cookie = _session_cookie(app)

    # Valid session, foreign Origin: 403 (CSRF from another site).
    r = phone.post("/api/ping", headers={
        **PHONE_HOST, "cookie": cookie,
        "origin": "https://evil.example"})
    assert r.status_code == 403
    # Valid session, no Origin at all: 403.
    r = phone.post("/api/ping", headers={**PHONE_HOST, "cookie": cookie})
    assert r.status_code == 403
    # Valid session + same Origin but no CSRF token: 403.
    r = phone.post("/api/ping", headers={
        **PHONE_HOST, **PHONE_ORIGIN, "cookie": cookie})
    assert r.status_code == 403

    # A GET with the session sets the CSRF cookie; echoing it in the
    # header (with the same Origin) is the one way through.
    r = phone.get("/api/ping", headers={**PHONE_HOST, "cookie": cookie})
    assert r.status_code == 200
    csrf = phone.cookies.get("od_csrf")
    assert csrf
    r = phone.post("/api/ping", headers={
        **PHONE_HOST, **PHONE_ORIGIN,
        "cookie": f"{cookie}; od_csrf={csrf}",
        "x-csrf-token": csrf})
    assert r.status_code == 200
    # A wrong token is refused even with the right Origin.
    r = phone.post("/api/ping", headers={
        **PHONE_HOST, **PHONE_ORIGIN,
        "cookie": f"{cookie}; od_csrf={csrf}",
        "x-csrf-token": "not-the-token"})
    assert r.status_code == 403


def test_header_token_post_needs_no_origin_or_csrf(tmp_path):
    # Non-browser clients present the token in a header a cross-origin
    # page cannot set; they keep working without Origin/CSRF.
    app = _app(tmp_path)
    desktop = _client(app, peer=("127.0.0.1", 44444))
    desktop.get("/", headers=LOCAL_HOST)
    token = (tmp_path / "desktop-token").read_text(
        encoding="utf-8").strip()
    api = _client(app, peer=REMOTE)
    r = api.post("/api/ping", headers={
        **PHONE_HOST, "x-ora-dot-token": token})
    assert r.status_code == 200


# --- 6. cookie flags ----------------------------------------------------------

def test_https_session_and_csrf_cookies_are_secure(tmp_path):
    app = _app(tmp_path)
    phone = _client(app, peer=REMOTE)
    cookie = _session_cookie(app)
    r = phone.get("/api/ping", headers={**PHONE_HOST, "cookie": cookie})
    set_cookie = r.headers.get("set-cookie", "")
    assert "od_csrf=" in set_cookie
    assert "Secure" in set_cookie          # https public host
    assert "SameSite=lax" in set_cookie
    # Session cookie attributes themselves (claim/refresh path).
    kwargs = sessions.cookie_kwargs(secure=True)
    assert kwargs["secure"] is True
    assert kwargs["httponly"] is True
    assert kwargs["samesite"] == "lax"
    kwargs = sessions.cookie_kwargs(secure=False)
    assert kwargs["secure"] is False       # plain-HTTP LAN keeps working
    assert kwargs["httponly"] is True


# --- 7. login/invite rate-limit foundation ------------------------------------

def test_auth_rate_limit_buckets_are_separate_and_hashed(tmp_path):
    db = _db(tmp_path)
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    ip = "203.0.113.77"
    for _ in range(5):
        sessions.record_auth_attempt(db, "login", ip, success=False, now=t0)
    status = sessions.auth_rate_status(db, "login", ip, now=t0)
    assert status["allowed"] is False
    assert status["retry_after_seconds"] > 0
    # Invite and pairing-claim buckets are not locked by login failures.
    assert sessions.auth_rate_status(db, "invite", ip, now=t0)["allowed"]
    assert sessions.claim_rate_status(db, ip, now=t0)["allowed"]
    # Another IP is unaffected; the lockout expires.
    assert sessions.auth_rate_status(
        db, "login", "198.51.100.9", now=t0)["allowed"]
    assert sessions.auth_rate_status(
        db, "login", ip, now=t0 + timedelta(minutes=16))["allowed"]
    # Success clears that bucket+IP's failures.
    sessions.record_auth_attempt(db, "login", ip, success=True, now=t0)
    assert sessions.auth_rate_status(db, "login", ip, now=t0)["allowed"]
    # Nothing stored identifies the caller: no raw IP in the table.
    rows = db.query("SELECT bucket, key_hash FROM auth_attempts")
    assert rows
    assert all(ip not in (r["bucket"] + r["key_hash"]) for r in rows)
