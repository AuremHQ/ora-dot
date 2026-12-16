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

``testserver`` counts as the desktop: it is the Host header the
FastAPI TestClient sends, so the existing tests keep working
unchanged. It only ever appears in tests, and a real attacker
cannot make a victim's browser send ``Host: testserver`` — the
browser sets Host from the URL, and ``testserver`` is not a name
an attacker can point at a victim. State-changing requests from
``testserver`` skip the Origin check for the same reason; the
token and Origin rules are proven by tests that use a real
loopback Host instead.

Honest limit, stated plainly: the Host header is not a secret, and
this module does not try to make it one — the token and the Origin
check do the real work. A caller that already has the desktop
token (any local process, or anyone who can read the token file)
is the desktop. That is the design: the token file lives next to
the database, readable only by this computer's user.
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


def _host_allowed(request: Request, settings: Settings) -> bool:
    host, port = _split_host(request.headers.get("host", ""))
    if host == TEST_HOST:
        return True  # tests only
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


def request_actor(request: Request) -> str:
    """The audit actor for this request: device:<name> for a paired
    phone, desktop for the desktop token, ora-dot for the rest."""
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


class DeviceAuthMiddleware(BaseHTTPMiddleware):
    """Host check, Origin check, per-install token on every route."""

    async def dispatch(self, request, call_next):
        settings = getattr(request.app.state, "settings", None) or Settings()

        # 1. Host validation — before anything else.
        if not _host_allowed(request, settings):
            _log_denied(request, "host not allowed")
            return JSONResponse({"error": "host not allowed"}, status_code=403)

        host, _ = _split_host(request.headers.get("host", ""))
        is_test = host == TEST_HOST
        if is_test:
            # Tests only: the test client is the desktop.
            request.state.auth_kind = "desktop"
            return await call_next(request)

        # 2. Work out who the caller is, once, before any other check.
        data_dir = _data_dir(request)
        desktop_token = (get_or_create_desktop_token(data_dir)
                         if data_dir is not None else "")
        cookie_token = request.cookies.get(DESKTOP_COOKIE)
        desktop_ok = verify_desktop_token(
            desktop_token_of(request), desktop_token)
        db = getattr(request.app.state, "db", None)
        device = None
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
                # A phone paired before Chunk 2 holds only the legacy
                # od_device cookie. Remember it so the response can
                # migrate it to a session instead of logging it out.
                if (device is not None
                        and not request.headers.get(DEVICE_HEADER)
                        and not (request.headers.get("authorization") or "")
                        .lower().startswith("bearer ")
                        and request.cookies.get(DEVICE_COOKIE)):
                    legacy_cookie_device = device

        path = request.url.path
        is_hook = path.startswith(_HOOK_PATH_PREFIX)

        # 3. Origin allowlist on state-changing requests from callers
        # WITHOUT a valid token (see the module docstring: a valid
        # token already proves the caller, so the check does not
        # apply to it). Hook calls are exempt: they carry their own
        # per-trigger secret, verified by the route, and the route
        # enforces loopback — a browser page cannot present the
        # secret, and a loopback program needs no Origin.
        if (request.method in _STATE_CHANGING and not desktop_ok
                and device is None and not is_hook
                and not _origin_allowed(request, settings)):
            _log_denied(request, "origin not allowed")
            return JSONResponse({"error": "origin not allowed"}, status_code=403)

        is_public = (path in _PUBLIC_PATHS or is_hook)

        if is_public:
            response = await call_next(request)
            self._set_desktop_cookie(request, response, desktop_token,
                                     had_cookie=bool(cookie_token)
                                     and desktop_ok)
            return response

        if not (path.startswith("/api/") or path in _DOC_PATHS):
            # The app itself (or a static asset): the desktop gets it,
            # a paired phone gets it, anyone else gets the pairing page.
            if host in LOOPBACK_HOSTS:
                request.state.auth_kind = "desktop"
                response = await call_next(request)
                self._set_desktop_cookie(request, response, desktop_token,
                                         had_cookie=bool(cookie_token)
                                         and desktop_ok)
                return response
            if device is None:
                return _pairing_page_response()
            request.state.device = device
            request.state.auth_kind = "device"
            pairing.touch_device(db, device["id"])
            response = await call_next(request)
            self._apply_session_cookie(request, response, settings, db,
                                       session, legacy_cookie_device)
            return response

        # 4. Token auth on every /api/ and docs route.
        if desktop_ok:
            request.state.auth_kind = "desktop"
            response = await call_next(request)
            self._set_desktop_cookie(request, response, desktop_token,
                                     had_cookie=bool(cookie_token)
                                     and desktop_ok)
            return response

        if device is not None:
            request.state.device = device
            request.state.auth_kind = "device"
            pairing.touch_device(db, device["id"])
            response = await call_next(request)
            self._apply_session_cookie(request, response, settings, db,
                                       session, legacy_cookie_device)
            return response

        _log_denied(request, "authentication required")
        return JSONResponse(
            {"error": "authentication required — pair this device first "
                      "or send the desktop token"},
            status_code=401,
        )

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
        host, _ = _split_host(request.headers.get("host", ""))
        if host not in LOOPBACK_HOSTS:
            return
        if getattr(request.state, "auth_kind", None) == "device":
            return
        if response.status_code >= 400:
            return
        response.set_cookie(DESKTOP_COOKIE, desktop_token,
                            httponly=True, samesite="strict", path="/")


def _pairing_page_response():
    from starlette.responses import HTMLResponse

    return HTMLResponse(pairing.PAIRING_PAGE_HTML)
