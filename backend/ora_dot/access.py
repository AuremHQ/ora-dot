"""Who may reach the app — the pairing gate (Phase 5).

The desktop (this computer) works exactly as before: no sign-in, no
token. A phone over the tunnel or the local network is a different
story — it gets nothing until it is paired.

How the app tells them apart: the Host header. The desktop opens
``127.0.0.1:<port>`` or ``localhost:<port>``; a phone comes in on
the tunnel hostname or the machine's LAN address. (The connection
itself always lands on loopback — a tunnel forwards there — so the
client IP cannot tell them apart. The Host header can.)

A paired phone proves itself with its device token — the
``X-Ora-Dot-Token`` header, an ``Authorization: Bearer`` header, or
the ``od_device`` cookie the claim endpoint sets. The middleware
checks the token against the devices table and, when it is good,
marks the request with the device (``request.state.device``) so the
API can audit the action as ``device:<name>``.

What a phone without a token gets: ``401 {"error": "device not
paired"}`` on any ``/api/`` path, and the pairing page on any other
path — the app itself never loads for it.

Honest limit, stated plainly: the Host header is not a secret. A
client that already has the tunnel URL can send ``Host: 127.0.0.1``
and walk past this gate. The gate stops a phone that opens the link
without pairing — it is not a defence against a forged header. Full
token auth for every request, desktop included, is a later step if
Teji wants it; Phase 5 is the pairing flow itself.

``testserver`` counts as local: it is the Host header the FastAPI
TestClient sends, so the existing tests keep working unchanged.
It only ever appears in tests.
"""

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import pairing

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}

DEVICE_COOKIE = "od_device"
DEVICE_HEADER = "x-ora-dot-token"

# Paths a phone may use without a token: the pairing flow itself, and
# the setup status the pairing page reads to say whether pairing is on.
_PUBLIC_PATHS = ("/api/pairing/", "/api/setup/status", "/pair")


def _host_of(request: Request) -> str:
    host = (request.headers.get("host") or "").strip().lower()
    # Strip the port, and the brackets around an IPv6 address.
    if host.startswith("["):
        host = host.split("]", 1)[0].lstrip("[")
    else:
        host = host.split(":", 1)[0]
    return host


def is_local_host(request: Request) -> bool:
    """True for the desktop on this machine (and for tests)."""
    return _host_of(request) in LOCAL_HOSTS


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


def request_device(request: Request) -> dict | None:
    """The paired device behind this request, if any."""
    return getattr(request.state, "device", None)


def request_actor(request: Request) -> str:
    """The audit actor for this request: device:<name> for a paired
    phone, ora-dot for everything else."""
    device = request_device(request)
    if device is not None:
        return f"device:{device['name']}"
    return "ora-dot"


class DeviceAuthMiddleware(BaseHTTPMiddleware):
    """Gate non-local requests behind a paired device token."""

    async def dispatch(self, request, call_next):
        if is_local_host(request):
            return await call_next(request)

        path = request.url.path
        if any(path == p or path.startswith(p) for p in _PUBLIC_PATHS):
            return await call_next(request)

        db = request.app.state.db
        token = device_token_of(request)
        device = pairing.verify_device_token(db, token) if token else None
        if device is None:
            if path.startswith("/api/"):
                return JSONResponse(
                    {"error": "device not paired — pair this device first"},
                    status_code=401,
                )
            return _pairing_page_response()

        request.state.device = device
        pairing.touch_device(db, device["id"])
        return await call_next(request)


def _pairing_page_response():
    from starlette.responses import HTMLResponse

    return HTMLResponse(pairing.PAIRING_PAGE_HTML)
