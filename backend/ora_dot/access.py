"""Who may reach the app — Host check, Origin check, per-install token.

This is the P0 security fix (2026-11-23). Before it, any website the
user visited could POST to the loopback server and run the shell tool
on this computer: there was no Origin check, no token on any route,
and the only gate was a Host-header check the code itself admitted
could be forged. This module closes that hole in layers:

1. Host validation. Only the loopback hosts (127.0.0.1, localhost,
   ::1, on the configured port), the configured public URL's host
   (the tunnel a paired phone comes in on), and ``testserver``
   (tests only) are accepted. Anything else gets 403, before any
   other check runs.
2. Per-install desktop token. A random token (``odd_`` + 32 bytes) is
   created once per install and stored in ``data/desktop-token``
   (mode 0600 where the OS honours it). It is required on EVERY
   route — including ``/api/health`` and ``/docs`` — except the
   pairing bootstrap paths. The desktop browser gets it as an
   HttpOnly, SameSite=Strict cookie the first time it loads the app
   from a loopback host, so the unmodified UI keeps working. A
   paired phone proves itself with its own device token instead.
   The token is never logged and never appears in any API response.
3. Origin allowlist on state-changing requests from callers WITHOUT
   a valid token. POST/PUT/DELETE/PATCH with a foreign Origin — or
   with a missing or ``null`` Origin — get 403. The allowed origins
   are the loopback origins and the configured public URL's origin.
   A request that presents a valid token is already authenticated,
   so the Origin check does not apply to it: a cross-origin page
   cannot present a valid token (the desktop cookie is
   SameSite=Strict, the device cookie is SameSite=Lax and is not
   sent on cross-site POSTs, and a custom token header needs a CORS
   preflight the app does not grant). The Origin check therefore
   guards exactly the requests that have no token — above all the
   public pairing-claim endpoint. API clients (curl, scripts) that
   send the token need no Origin header.
4. The approval gate (Dot v2, Permission Model v2) — the shell tool
   is back, gated, and file tools reach the whole PC, gated. Even a
   caller that gets through the layers above cannot make Dot act
   without the user: a change needs an approval card, a live delete
   needs two confirmations, and file or page content is never an
   instruction (see gates.py). The one thing tools never touch is
   the desktop-token file and the database file itself.

What a caller without a token gets: 401 ``{"error": "authentication
required"}`` on any ``/api/`` or docs path, and the pairing page on
any other path — the app itself never loads for it.

Phase 0 (multi-user v2, 2026-12-16) — Host is never proof of who
the caller is. Before this, ``Host: localhost`` alone made a caller
"the desktop" and handed it the desktop-token cookie, and
``Host: testserver`` was full desktop auth on every route: any
client that can reach the port (LAN, a mis-bound interface, a
tunnel that forwards a chosen Host) could forge either. Now:

- Desktop bootstrap (the app shell + desktop cookie without a
  token) needs ALL of: a loopback Host, a loopback TCP peer, and
  no proxy/tunnel forwarded headers. Behind the tunnel the peer
  is loopback too, so the forwarded headers are what prove the
  caller is remote. A forged Host from anywhere else gets the
  pairing page and 401s, exactly like any stranger.
- ``testserver`` counts as the desktop only when the peer is the
  TestClient itself (``testclient``) — a remote caller forging
  that Host gets nothing.
- Every state-changing request that relies on a cookie (desktop,
  session or device) needs an allowed Origin AND the CSRF
  double-submit token (``od_csrf`` cookie echoed in the
  ``x-csrf-token`` header). Header-token clients are exempt: a
  cross-origin page cannot set that header without a CORS
  preflight this app never grants. The public pairing claim keeps
  its Origin check + rate limit (it is the login door; there is
  no session yet to bind a CSRF token to).
- No session, no data: without a valid desktop token, device
  token or server-side session, the API answers 401 and every
  other path answers the pairing page (public static PWA assets
  and the pairing bootstrap excepted — they carry no user data).

Multi-user v2 wiring (2026-12-16): a valid ``od_user_session``
cookie (auth_v2, DB-verified on EVERY request — suspend/revoke is
instant) attaches ``request.state.user`` as the actor. The owner
role gets the whole app; a member is confined to /auth/*, /api/me/*,
POST /api/chat and their own chat-run polling — every other /api/*
path answers 404, so owner data does not even leak its existence.
Desktop token / paired device are the owner's own machine/phone and
keep full access exactly as before. Public auth doors (login, invite
claim, reset) keep the Origin check; cookie mutations keep Phase 0
CSRF (od_csrf), admin45 included.

Honest limit, stated plainly: the Host header is not a secret, and
this module does not try to make it one — the session/token, the
Origin check and the CSRF token do the real work. A caller that
already has the desktop token (any local process, or anyone who
can read the token file) is the desktop. That is the design: the
token file lives next to the database, readable only by this
computer's user.
"""

import contextlib
import hmac
import os
import secrets
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import audit, pairing, sessions
from .config import Settings

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
# The Host header the FastAPI TestClient sends. Tests only — see the
# module docstring for why this is safe.
TEST_HOST = "testserver"

DEVICE_COOKIE = "od_device"
DEVICE_HEADER = "x-ora-dot-token"

# CSRF double-submit cookie: set by the server on authenticated
# responses, readable by the app's own JS (not HttpOnly — that is
# the point of double-submit), echoed back in CSRF_HEADER on every
# cookie-authenticated state-changing request. SameSite=Lax to
# match the session cookie; Secure whenever the request is HTTPS.
CSRF_COOKIE = "od_csrf"
CSRF_HEADER = "x-csrf-token"

DESKTOP_COOKIE = "od_desktop"
DESKTOP_PREFIX = "odd_"
DESKTOP_TOKEN_FILE = "desktop-token"

# Paths any caller may use without a token: the pairing flow itself
# (claim + status) and the setup status the pairing page reads.
# The PWA files are public static assets with no data in them:
# Chrome fetches the manifest and its icons without cookies, and
# an unpaired phone otherwise gets the pairing page for them,
# which would make "Install on home screen" impossible
# (2026-12-16). The PNG paths are Teji's Dot logo (pwa_icons.py).
_PUBLIC_PATHS = ("/api/pairing/claim", "/api/pairing/status",
                 "/api/setup/status", "/pair",
                 "/manifest.webmanifest", "/sw.js", "/icon.svg",
                 "/icon-192.png", "/icon-512.png",
                 "/icon-maskable-512.png", "/apple-touch-icon.png")
# Phase 2 (triggers): the loopback webhook receiver lives under
# this prefix. The desktop token is NOT the auth there — each hook
# has its own secret, verified by the route. The route itself
# enforces loopback (host check), so a public/tunnel hostname
# never reaches a hook.
_HOOK_PATH_PREFIX = "/api/hooks/"
# Multi-user v2: auth_v2 session cookie + its public doors. Login /
# invite claim / reset have no session yet, so like pairing claim
# they keep Origin + auth_v2 rate limit, no CSRF token to bind to.
USER_SESSION_COOKIE = "od_user_session"
_PUBLIC_AUTH_PATHS = ("/auth/login", "/auth/invite/claim",
                      "/auth/reset/request", "/auth/reset/confirm",
                      "/auth/bootstrap-status")
# G3: login/invite/reset page app shell hai (React AuthGate) — bina
# login ke shell milna chahiye warna member login page tak pahunchega
# hi nahi (pairing page aa jata tha). Shell me data nahi hota; har
# /api/* aur /auth/* data route pehle jaisa gated hai. Invite/reset
# token URL fragment (#token=) me aata hai, server tak jaata hi nahi.
_PUBLIC_SHELL_PATHS = ("/login", "/invite", "/reset")


def _member_allowed(path: str, method: str) -> bool:
    """Member confinement allowlist. Everything else under /api/ is
    404 for a member — owner surfaces do not leak existence."""
    if path.startswith("/auth/") or path == "/api/me" \
            or path.startswith("/api/me/"):
        return True
    if path == "/api/fix-bot/status" and method == "GET":
        return True  # route sirf apne scope ke events deta hai
    if path == "/api/chat" and method == "POST":
        return True
    if path.startswith("/api/chat/runs/"):
        return True  # run ownership re-checked in the route (multiuser)
    return False
# Paths that are documentation, not data — still token-gated.
_DOC_PATHS = ("/docs", "/redoc", "/openapi.json")

_STATE_CHANGING = {"POST", "PUT", "DELETE", "PATCH"}

# The desktop token, keyed by data dir, for the rare case the token
# file cannot be written (read-only dir): the process still uses one
# consistent token until it restarts. The file is the source of truth
# whenever it can be read.
_TOKEN_CACHE: dict[str, str] = {}


def _split_host(raw: str) -> tuple[str, str | None]:
    """Split a Host header into (hostname, port-or-None)."""
    raw = (raw or "").strip().lower()
    if raw.startswith("["):
        host, _, rest = raw.partition("]")
        return host.lstrip("["), rest.lstrip(":") or None
    if ":" in raw:
        host, _, port = raw.rpartition(":")
        return host, port or None
    return raw, None


def _public_hostname(settings: Settings) -> str | None:
    url = (getattr(settings, "public_url", "") or "").strip()
    if not url:
        return None
    parsed = urlparse(url if "://" in url else "https://" + url)
    return (parsed.hostname or "").lower() or None


def peer_host(request) -> str | None:
    """The TCP peer address, as the server saw it (never a header)."""
    client = getattr(request, "client", None)
    return client.host if client else None


# Headers a proxy/tunnel adds. Their presence proves the TCP peer
# is the tunnel, not the caller — so a loopback peer carrying any
# of these is a REMOTE caller and never bootstraps the desktop.
_FORWARDED_HEADERS = ("cf-connecting-ip", "x-forwarded-for",
                      "x-forwarded-host", "x-forwarded-proto",
                      "forwarded")


def via_proxy(request) -> bool:
    return any(request.headers.get(h) for h in _FORWARDED_HEADERS)


def is_test_client(request) -> bool:
    """The FastAPI TestClient, and only it: testserver Host + the
    testclient peer together. Either one alone proves nothing."""
    host, _ = _split_host(request.headers.get("host", ""))
    # Forwarded headers ke saath testserver bhi remote hai — leak
    # proof ne ye cell khula dikhaya tha (peer asal me testclient
    # ho tab bhi proxy ke peeche wala caller desktop nahi hai).
    return (host == TEST_HOST and peer_host(request) == "testclient"
            and not via_proxy(request))


def is_local_desktop_request(request) -> bool:
    """A caller that is really on this computer: loopback Host,
    loopback peer, no proxy headers. This — never the Host header
    alone — is what may bootstrap the desktop cookie."""
    host, _ = _split_host(request.headers.get("host", ""))
    return (host in LOOPBACK_HOSTS
            and peer_host(request) in LOOPBACK_HOSTS
            and not via_proxy(request))


def _host_allowed(request: Request, settings: Settings) -> bool:
    host, port = _split_host(request.headers.get("host", ""))
    if host == TEST_HOST:
        return is_test_client(request)  # tests only, peer-checked
    if host in LOOPBACK_HOSTS:
        if port is None:
            return True
        try:
            return int(port) == settings.port
        except ValueError:
            return False
    public = _public_hostname(settings)
    return bool(public) and host == public


def _allowed_origins(settings: Settings) -> set[str]:
    port = settings.port
    origins = {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
    }
    url = (getattr(settings, "public_url", "") or "").strip()
    if url:
        parsed = urlparse(url if "://" in url else "https://" + url)
        if parsed.hostname:
            scheme = (parsed.scheme or "https").lower()
            origin = f"{scheme}://{parsed.hostname.lower()}"
            if parsed.port:
                origin += f":{parsed.port}"
            origins.add(origin)
    return origins


def _origin_allowed(request: Request, settings: Settings) -> bool:
    origin = (request.headers.get("origin") or "").strip().lower()
    if not origin or origin == "null":
        return False
    return origin in _allowed_origins(settings)


def get_or_create_desktop_token(data_dir: Path) -> str:
    """The per-install desktop token: read it, or create it once.

    The token is a random value stored in ``<data_dir>/desktop-token``.
    It is created with mode 0600 where the OS honours it, and it is
    never logged or returned by any API.
    """
    path = Path(data_dir) / DESKTOP_TOKEN_FILE
    key = str(path)
    try:
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    except OSError:
        if key in _TOKEN_CACHE:
            return _TOKEN_CACHE[key]
    token = DESKTOP_PREFIX + secrets.token_urlsafe(32)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, token.encode("utf-8"))
        finally:
            os.close(fd)
    except FileExistsError:
        # Another process created it first — read what is there.
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    except OSError:
        pass
    _TOKEN_CACHE[key] = token
    return token


def rotate_desktop_token(data_dir: Path) -> bool:
    """Replace the per-install desktop token with a fresh random one.

    The Profile pane's "change PIN": the repo has no PIN, so rotating
    this token is the equivalent — the old token stops working at
    once. The new token is written atomically (temp file + rename,
    mode 0600) and the in-process cache is cleared, so the next
    request reads the new file. The token value is never logged and
    never returned — callers get True/False only. The desktop browser
    picks up a fresh cookie the next time it loads the app from
    loopback; a paired phone is unaffected (device tokens are
    separate). Returns False only when the new token cannot be
    written — the old token then stays in place.
    """
    path = Path(data_dir) / DESKTOP_TOKEN_FILE
    key = str(path)
    token = DESKTOP_PREFIX + secrets.token_urlsafe(32)
    tmp_path = path.with_name(DESKTOP_TOKEN_FILE + ".tmp")
    try:
        fd = os.open(tmp_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, token.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    _TOKEN_CACHE.pop(key, None)
    return True


def verify_desktop_token(token: str | None, expected: str) -> bool:
    if not token or not expected:
        return False
    return hmac.compare_digest(token.strip(), expected)


def desktop_token_of(request: Request) -> str | None:
    """A desktop token from the header, the Bearer header, or the cookie."""
    token = request.headers.get(DEVICE_HEADER)
    if token:
        return token.strip()
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    cookie = request.cookies.get(DESKTOP_COOKIE)
    if cookie:
        return cookie.strip()
    return None


def device_token_of(request: Request) -> str | None:
    """A device token from the header, the Bearer header, or the cookie."""
    token = request.headers.get(DEVICE_HEADER)
    if token:
        return token.strip()
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    cookie = request.cookies.get(DEVICE_COOKIE)
    if cookie:
        return cookie.strip()
    return None


def request_auth_kind(request: Request) -> str | None:
    """How this request authenticated: "desktop", "device", or None."""
    return getattr(request.state, "auth_kind", None)


def is_desktop(request: Request) -> bool:
    """True when the caller proved itself with the desktop token
    (or is the test client, which counts as the desktop)."""
    return request_auth_kind(request) == "desktop"


def request_device(request: Request) -> dict | None:
    """The paired device behind this request, if any."""
    return getattr(request.state, "device", None)


def request_user(request: Request) -> dict | None:
    """The DB-verified auth_v2 user behind this request, if any."""
    return getattr(request.state, "user", None)


def request_actor(request: Request) -> str:
    """The audit actor for this request: user:<id> for an auth_v2
    session, device:<name> for a paired phone, desktop for the
    desktop token, ora-dot for the rest."""
    user = request_user(request)
    if user is not None:
        return f"user:{user['id']}"
    device = request_device(request)
    if device is not None:
        return f"device:{device['name']}"
    if is_desktop(request):
        return "desktop"
    return "ora-dot"


def _data_dir(request: Request) -> Path | None:
    db = getattr(request.app.state, "db", None)
    if db is not None and getattr(db, "path", None) is not None:
        return Path(db.path).parent
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        return Path(settings.data_dir)
    return None


def _log_denied(request: Request, reason: str) -> None:
    """A failed auth attempt leaves a trace in the audit log — never
    the token or code that was tried."""
    # The auth decision must never depend on the audit log.
    db = getattr(request.app.state, "db", None)
    if db is None:
        return
    with contextlib.suppress(sqlite3.Error):
        audit.log_event(db, actor="auth", kind="auth", action="denied",
                        target=request.url.path, detail=reason,
                        status="denied")


def is_https_request(request: Request, settings: Settings) -> bool:
    """True when the browser reached us over HTTPS — directly, via the
    tunnel's forwarded-proto header, or on the configured public
    (https) host. Decides the Secure flag on the session cookie."""
    if request.url.scheme == "https":
        return True
    forwarded = (request.headers.get("x-forwarded-proto") or "").lower()
    if forwarded.split(",")[0].strip() == "https":
        return True
    public = _public_hostname(settings)
    host, _ = _split_host(request.headers.get("host", ""))
    return bool(public and host == public
                and (settings.public_url or "").startswith("https://"))


def _csrf_ok(request: Request) -> bool:
    """Double-submit check: cookie and header must both be present
    and equal. A cross-origin page can make the browser SEND the
    cookie (same-site) but cannot READ it, so it cannot echo it."""
    cookie = request.cookies.get(CSRF_COOKIE) or ""
    header = request.headers.get(CSRF_HEADER) or ""
    return bool(cookie and header
                and hmac.compare_digest(cookie, header))


_AUTH_SERVICE_CACHE: dict[str, object] = {}


def _lazy_auth_service(db):
    """auth_v2 service for the app DB when main.py did not install
    one. Lazy import: an install without argon2-cffi keeps working
    exactly as before, user sessions simply never verify."""
    path = str(getattr(db, "path", "") or "")
    if not path:
        return None
    if path not in _AUTH_SERVICE_CACHE:
        try:
            from .auth_v2 import AuthService
            _AUTH_SERVICE_CACHE[path] = AuthService(path)
        except Exception:
            _AUTH_SERVICE_CACHE[path] = None
    return _AUTH_SERVICE_CACHE[path]


class DeviceAuthMiddleware(BaseHTTPMiddleware):
    """Host check, Origin check, per-install token on every route."""

    async def dispatch(self, request, call_next):
        settings = getattr(request.app.state, "settings", None) or Settings()

        # 1. Host validation — a routing allowlist, before anything
        # else. It proves nothing about the caller (Phase 0).
        if not _host_allowed(request, settings):
            _log_denied(request, "host not allowed")
            return JSONResponse({"error": "host not allowed"}, status_code=403)

        if is_test_client(request):
            # Tests only, peer-checked: the TestClient is the desktop.
            request.state.auth_kind = "desktop"
            return await call_next(request)

        # 2. Work out who the caller is, once, before any other check.
        # A header/Bearer token and a cookie are tracked separately:
        # only cookie-reliant requests can be CSRF'd, so only they
        # owe an Origin + CSRF token on state-changing calls.
        data_dir = _data_dir(request)
        desktop_token = (get_or_create_desktop_token(data_dir)
                         if data_dir is not None else "")
        cookie_token = request.cookies.get(DESKTOP_COOKIE)
        header_token = request.headers.get(DEVICE_HEADER)
        auth_header = request.headers.get("authorization") or ""
        bearer_token = (auth_header[7:].strip()
                        if auth_header.lower().startswith("bearer ")
                        else None)
        presented_header = header_token or bearer_token
        desktop_header_ok = verify_desktop_token(presented_header,
                                                 desktop_token)
        desktop_cookie_ok = verify_desktop_token(cookie_token,
                                                 desktop_token)
        desktop_ok = desktop_header_ok or desktop_cookie_ok
        db = getattr(request.app.state, "db", None)
        device = None
        device_header_ok = False
        session = None
        legacy_cookie_device = None
        if not desktop_ok and db is not None:
            # Chunk 2: the 90-day browser session cookie is the normal
            # way a paired phone proves itself now.
            session_token = request.cookies.get(sessions.SESSION_COOKIE)
            if session_token:
                session = sessions.verify_session(db, session_token)
            if session is not None:
                device = {"id": session["device_id"],
                          "name": session["device_name"]}
                request.state.session = session
            else:
                token = device_token_of(request)
                if token:
                    device = pairing.verify_device_token(db, token)
                device_header_ok = bool(
                    device is not None and presented_header
                    and pairing.verify_device_token(db, presented_header))
                # A phone paired before Chunk 2 holds only the legacy
                # od_device cookie. Remember it so the response can
                # migrate it to a session instead of logging it out.
                if (device is not None and not presented_header
                        and request.cookies.get(DEVICE_COOKIE)):
                    legacy_cookie_device = device

        # Multi-user v2: od_user_session, DB-verified every request.
        # Verified even beside a desktop cookie so the owner can use
        # the admin panel from the desktop browser after /auth/login.
        user_actor = None
        user_cookie = request.cookies.get(USER_SESSION_COOKIE)
        if user_cookie:
            auth_svc = getattr(request.app.state, "auth_v2", None)
            if auth_svc is None and db is not None:
                auth_svc = _lazy_auth_service(db)
                if auth_svc is not None:
                    request.app.state.auth_v2 = auth_svc
            if auth_svc is not None:
                with contextlib.suppress(Exception):
                    user_actor = auth_svc.verify_session(user_cookie)
            if user_actor is not None:
                request.state.user = user_actor

        path = request.url.path
        is_hook = path.startswith(_HOOK_PATH_PREFIX)
        is_public = (path in _PUBLIC_PATHS or is_hook
                     or path in _PUBLIC_AUTH_PATHS)
        header_authed = desktop_header_ok or device_header_ok
        cookie_authed = (desktop_cookie_ok or session is not None
                         or legacy_cookie_device is not None
                         or user_actor is not None)
        # The real desktop browser, before it holds any cookie: a
        # loopback peer on a loopback Host with no proxy headers.
        local_desktop = is_local_desktop_request(request)

        # 3. Origin + CSRF on state-changing requests. Hook calls are
        # exempt: they carry their own per-trigger secret, verified
        # by the route, and the route enforces a loopback peer.
        # Header-token clients are exempt (see module docstring).
        # Everyone else — cookie-authenticated, the local desktop
        # bootstrap, and unauthenticated callers at the public
        # pairing door — must present an allowed Origin, and a
        # cookie-authenticated caller must also echo the CSRF token.
        # The demo portal's own forms carry no CSRF token; it is
        # loopback-only demo data, so Origin alone guards it.
        if (request.method in _STATE_CHANGING and not is_hook
                and not header_authed):
            if not _origin_allowed(request, settings):
                _log_denied(request, "origin not allowed")
                return JSONResponse({"error": "origin not allowed"},
                                    status_code=403)
            if (cookie_authed and not is_public
                    and not path.startswith("/demo/")
                    and not _csrf_ok(request)):
                _log_denied(request, "csrf token missing or wrong")
                return JSONResponse(
                    {"error": "csrf token missing or wrong — reload "
                              "the app and try again"},
                    status_code=403)

        if is_public:
            # Public bootstrap paths still learn who is calling, so
            # a route can answer an authenticated caller with more
            # than it tells a stranger (setup/status owner name).
            if desktop_ok or local_desktop:
                request.state.auth_kind = "desktop"
            elif device is not None:
                request.state.device = device
                request.state.auth_kind = "device"
            elif user_actor is not None:
                request.state.auth_kind = "user"
            response = await call_next(request)
            self._set_desktop_cookie(request, response, desktop_token,
                                     had_cookie=bool(cookie_token)
                                     and desktop_ok)
            if (desktop_ok or device is not None or local_desktop
                    or user_actor is not None
                    or path.startswith("/auth/")):
                self._apply_csrf_cookie(request, response, settings)
            return response

        if path in _PUBLIC_SHELL_PATHS and device is None \
                and not desktop_ok and not local_desktop:
            # G3 shell only — AuthGate login/claim dikhata hai.
            if user_actor is not None:
                request.state.auth_kind = "user"
            response = await call_next(request)
            self._apply_csrf_cookie(request, response, settings)
            return response

        if not (path.startswith("/api/") or path.startswith("/auth/")
                or path in _DOC_PATHS):
            # The app itself (or a static asset): the real desktop
            # gets it, a paired phone gets it, anyone else gets the
            # pairing page. A forged loopback/testserver Host from a
            # remote or proxied caller is anyone else.
            if desktop_ok or local_desktop:
                request.state.auth_kind = "desktop"
                response = await call_next(request)
                self._set_desktop_cookie(request, response, desktop_token,
                                         had_cookie=bool(cookie_token)
                                         and desktop_ok)
                self._apply_csrf_cookie(request, response, settings)
                return response
            if device is None and user_actor is not None:
                # Signed-in user (owner or member) gets the app shell;
                # API confinement below decides what data they reach.
                request.state.auth_kind = "user"
                response = await call_next(request)
                self._apply_csrf_cookie(request, response, settings)
                return response
            if device is None:
                return _pairing_page_response()
            request.state.device = device
            request.state.auth_kind = "device"
            pairing.touch_device(db, device["id"])
            response = await call_next(request)
            self._apply_session_cookie(request, response, settings, db,
                                       session, legacy_cookie_device)
            self._apply_csrf_cookie(request, response, settings)
            return response

        # 4. Session/token auth on every /api/ and docs route. No
        # session, no data — the Host header never substitutes.
        if desktop_ok:
            request.state.auth_kind = "desktop"
            response = await call_next(request)
            self._set_desktop_cookie(request, response, desktop_token,
                                     had_cookie=bool(cookie_token)
                                     and desktop_ok)
            self._apply_csrf_cookie(request, response, settings)
            return response

        if device is not None:
            request.state.device = device
            request.state.auth_kind = "device"
            pairing.touch_device(db, device["id"])
            response = await call_next(request)
            self._apply_session_cookie(request, response, settings, db,
                                       session, legacy_cookie_device)
            self._apply_csrf_cookie(request, response, settings)
            return response

        if user_actor is not None:
            if (user_actor.get("role") != "owner"
                    and not _member_allowed(path, request.method)):
                # Member confinement: 404, no existence leak, audited.
                _log_denied(request, "member confinement")
                return JSONResponse({"error": "not found"}, status_code=404)
            request.state.auth_kind = "user"
            response = await call_next(request)
            self._apply_csrf_cookie(request, response, settings)
            return response

        _log_denied(request, "authentication required")
        return JSONResponse(
            {"error": "authentication required — pair this device first "
                      "or send the desktop token"},
            status_code=401,
        )

    @staticmethod
    def _apply_csrf_cookie(request, response, settings):
        """Set the CSRF double-submit cookie if the browser has none.

        Not HttpOnly (the app's JS reads it to echo the header),
        SameSite=Lax like the session cookie, Secure on HTTPS.
        An existing cookie is left alone so in-flight pages keep
        working; claim/logout rotate it (api/__init__.py).
        """
        if response.status_code >= 400:
            return
        if request.cookies.get(CSRF_COOKIE):
            return
        response.set_cookie(
            CSRF_COOKIE, secrets.token_urlsafe(32),
            max_age=sessions.SESSION_TTL_DAYS * 24 * 60 * 60,
            httponly=False, samesite="lax", path="/",
            secure=is_https_request(request, settings))

    @staticmethod
    def _apply_session_cookie(request, response, settings, db,
                              session, legacy_cookie_device):
        """Chunk 2 cookie upkeep on a successful device response.

        - Sliding expiry: a session inside its last 45 days was just
          extended server-side; re-set the cookie so the browser's
          90-day Max-Age matches.
        - Legacy migration: a pre-Chunk-2 phone presenting only the
          od_device cookie gets a real 90-day session minted and the
          legacy cookie cleared — no re-pairing, and from here the
          session expiry rules apply to it.
        """
        if response.status_code >= 400 or db is None:
            return
        secure = is_https_request(request, settings)
        if session is not None and session.get("refresh"):
            token = request.cookies.get(sessions.SESSION_COOKIE)
            if token:
                response.set_cookie(
                    sessions.SESSION_COOKIE, token,
                    **sessions.cookie_kwargs(secure=secure))
            return
        if legacy_cookie_device is not None:
            created = sessions.create_session(
                db, legacy_cookie_device["id"],
                user_agent=request.headers.get("user-agent", ""))
            if created.get("ok"):
                response.set_cookie(
                    sessions.SESSION_COOKIE, created["token"],
                    **sessions.cookie_kwargs(secure=secure))
                response.delete_cookie(DEVICE_COOKIE, path="/")

    @staticmethod
    def _set_desktop_cookie(request, response, desktop_token, had_cookie):
        """Hand the desktop browser its token cookie, once.

        Only for loopback requests that did not already carry a valid
        desktop cookie, and only on successful responses. The cookie
        is HttpOnly (no script can read it) and SameSite=Strict (it
        is only ever sent on same-origin requests), and it is a
        session cookie — closing the browser clears it, and loading
        the app again sets a fresh one. It is NOT set for a phone on
        the tunnel host: a phone must use its own device token.
        """
        if had_cookie or not desktop_token:
            return
        if not is_local_desktop_request(request):
            # A forged loopback Host from a remote/proxied caller
            # must never be handed the desktop token (Phase 0).
            return
        if getattr(request.state, "auth_kind", None) == "device":
            return
        if response.status_code >= 400:
            return
        settings = getattr(request.app.state, "settings", None) or Settings()
        response.set_cookie(DESKTOP_COOKIE, desktop_token,
                            httponly=True, samesite="strict", path="/",
                            secure=is_https_request(request, settings))


def _pairing_page_response():
    from starlette.responses import HTMLResponse

    return HTMLResponse(pairing.PAIRING_PAGE_HTML)
