"""Sentinel API wiring (Lane B, S0) — owner-only HTTP surface.

Endpoints (all owner-only, see below):
  GET  /api/sentinel/digest   -> store.digest()
  POST /api/sentinel/events   -> store.ingest(event, reproduced,
                                 confirmation_source)   [201]
  POST /api/sentinel/pause    -> store.pause()
  POST /api/sentinel/resume   -> store.resume()

The core is NOT this module: ``SentinelStore(data_dir,
audit_log=None)`` with ``ingest`` / ``digest`` / ``pause`` /
``resume`` is integrated by the coordinator from Lane A. This
module only wires HTTP to that interface:

- The store is built lazily on first use and cached on
  ``app.state.sentinel_store`` (tests/coordinator may inject one
  there directly; an injected store always wins). If the core
  module is not present yet, endpoints answer 503 — the app still
  starts, nothing crashes, no stub core is faked here.
- ``audit_log`` handed to the core is an adapter over the real
  audit log (audit.log_event): callable, and with log_event /
  record / log / append aliases, so the core can use whichever
  shape it expects. Detail text is redacted by audit.py itself.
- No fix, no auto-merge, no other action endpoint exists here.
  Ingest records; digest reads; pause/resume flip the core's own
  switch. That is the whole surface.

Owner-only, two layers:
1. access.py member confinement already 404s every /api/* path
   outside the member allowlist, /api/sentinel/* included.
2. This router re-checks per request (defense in depth, and so a
   bare mount is still safe): an auth_v2 user must have role
   "owner" (member/other -> 404, no existence leak, matching the
   confinement convention); desktop-token and paired-device
   callers are the owner's own machine/phone and pass; no auth
   state at all -> 401.

Secrets never echo: event payloads are scrubbed BEFORE the store
sees them (secret-named keys replaced, key=value / Bearer /
cookie shapes masked via audit.redact), every store return value
is scrubbed before it is serialised, validation errors are
generic (never the posted body — CV-4), and store exceptions map
to generic 422/500 bodies (exception text may carry a secret, so
it is never returned or logged here).
"""

import contextlib
import json
import re
import sqlite3
import threading
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import audit
from .access import request_auth_kind, request_user

try:  # Lane A core, integrated by the coordinator.
    from .sentinel import SentinelStore
except Exception:  # noqa: BLE001 — absent core must not break startup
    SentinelStore = None

sentinel_router = APIRouter(prefix="/api/sentinel", tags=["sentinel"])

_MAX_BODY_BYTES = 64 * 1024
_MAX_SOURCE_CHARS = 200
_SECRET_KEY = re.compile(
    r"(?i)(token|password|passwd|secret|api[_-]?key|auth|credential"
    r"|private[_-]?key|cookie|session)")
_REDACTED = "[REDACTED]"
# audit.redact covers token=/password=/Bearer/cookie shapes but not
# a bare "key=..." pair or a raw provider key in free text — an
# event detail quoting a log line is exactly where those appear.
_SECRET_SHAPE = re.compile(
    r"(?i)(\b(?:key|token|secret|password|passwd)\s*[:=]\s*)\S+"
    r"|\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|odd_[A-Za-z0-9_-]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b")
_store_lock = threading.Lock()


def scrub(value):
    """Deep-copy ``value`` with secrets removed: secret-named dict
    keys replaced wholesale, strings passed through audit.redact
    (key=value, Bearer, Authorization, cookie shapes). Non-JSON
    scalars from the core are stringified-then-redacted only when
    they are not plain int/float/bool/None."""
    if isinstance(value, dict):
        return {
            str(k): (_REDACTED if _SECRET_KEY.search(str(k))
                     else scrub(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        return _SECRET_SHAPE.sub(
            lambda m: (m.group(1) or "") + _REDACTED,
            audit.redact(value))
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return scrub(str(value))


class _AuditAdapter:
    """audit_log for the core: one real audit row per call,
    whichever calling shape the core uses. Never raises into the
    core — a missing DB simply drops the row (the ingest itself
    is the core's record; this is the app-level trace)."""

    def __init__(self, db, actor="sentinel"):
        self._db = db
        self._actor = actor

    def __call__(self, *args, **kwargs):
        if self._db is None:
            return None
        detail = kwargs.pop("detail", "")
        if args:
            detail = " ".join(str(a) for a in args) + (
                f" {detail}" if detail else "")
        with contextlib.suppress(sqlite3.Error, TypeError, ValueError):
            return audit.log_event(
                self._db,
                actor=str(kwargs.pop("actor", self._actor)),
                kind=str(kwargs.pop("kind", "sentinel")),
                action=str(kwargs.pop("action", "event")),
                target=str(kwargs.pop("target", "")),
                detail=str(detail),
                status=str(kwargs.pop("status", "ok")),
            )
        return None

    # Aliases for whichever shape the core expects.
    log_event = __call__
    record = __call__
    log = __call__
    append = __call__


def _require_owner(request: Request):
    """None = allowed; else the denial response. Member -> 404
    (no existence leak), unauthenticated -> 401."""
    user = request_user(request)
    if user is not None:
        if user.get("role") == "owner":
            return None
        return JSONResponse({"error": "not found"}, status_code=404)
    if request_auth_kind(request) in ("desktop", "device"):
        return None
    return JSONResponse({"error": "authentication required"},
                        status_code=401)


def _store(request: Request):
    """The injected/cached store, or build it once from settings.
    Returns None when the core module is not integrated yet."""
    store = getattr(request.app.state, "sentinel_store", None)
    if store is not None:
        return store
    if SentinelStore is None:
        return None
    with _store_lock:
        store = getattr(request.app.state, "sentinel_store", None)
        if store is None:
            settings = getattr(request.app.state, "settings", None)
            data_dir = (Path(settings.data_dir)
                        if settings is not None else Path("data"))
            db = getattr(request.app.state, "db", None)
            store = SentinelStore(data_dir,
                                  audit_log=_AuditAdapter(db))
            request.app.state.sentinel_store = store
    return store


def _unavailable():
    return JSONResponse({"error": "sentinel core not available"},
                        status_code=503)


def _call(fn, *, ok_status=200, default=None):
    """Run one core call; scrub the result; generic errors only."""
    try:
        result = fn()
    except ValueError:
        return JSONResponse({"error": "invalid sentinel request"},
                            status_code=422)
    except Exception:  # noqa: BLE001 — text may carry a secret
        return JSONResponse({"error": "sentinel unavailable"},
                            status_code=500)
    if result is None:
        result = default if default is not None else {"ok": True}
    elif isinstance(result, dict):
        result = {"ok": True, **result} if "ok" not in result else result
    else:
        result = {"ok": True, "result": result}
    return JSONResponse(scrub(result), status_code=ok_status)


@sentinel_router.get("/digest")
def get_digest(request: Request):
    denied = _require_owner(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _unavailable()
    # Digest shape is the core's own — return it as-is (scrubbed),
    # no ok-wrapper injected into a read model.
    try:
        result = store.digest()
    except ValueError:
        return JSONResponse({"error": "invalid sentinel request"},
                            status_code=422)
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "sentinel unavailable"},
                            status_code=500)
    if isinstance(result, dict):
        return JSONResponse(scrub(result))
    if result is None:
        return JSONResponse({})
    return JSONResponse({"digest": scrub(result)})


@sentinel_router.post("/events")
async def post_event(request: Request):
    denied = _require_owner(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _unavailable()
    raw = await request.body()
    if len(raw) > _MAX_BODY_BYTES:
        return JSONResponse({"error": "event too large"},
                            status_code=413)
    try:
        body = json.loads(raw) if raw else None
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid sentinel request"},
                            status_code=422)
    # Two accepted shapes: {"event": {...}, "reproduced": ...,
    # "confirmation_source": ...} or a flat event dict (the two
    # flag keys, if present, are lifted out of it).
    if "event" in body:
        event = body.get("event")
        reproduced = body.get("reproduced", False)
        source = body.get("confirmation_source")
    else:
        event = {k: v for k, v in body.items()
                 if k not in ("reproduced", "confirmation_source")}
        reproduced = body.get("reproduced", False)
        source = body.get("confirmation_source")
    if not isinstance(event, dict) or not event:
        return JSONResponse({"error": "invalid sentinel request"},
                            status_code=422)
    if not isinstance(reproduced, bool):
        return JSONResponse({"error": "invalid sentinel request"},
                            status_code=422)
    if source is not None:
        if not isinstance(source, str) \
                or len(source) > _MAX_SOURCE_CHARS:
            return JSONResponse({"error": "invalid sentinel request"},
                                status_code=422)
        source = scrub(source.strip()) or None
    clean_event = scrub(event)
    return _call(
        lambda: store.ingest(clean_event, reproduced, source),
        ok_status=201)


@sentinel_router.post("/pause")
def post_pause(request: Request):
    denied = _require_owner(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _unavailable()
    return _call(store.pause, default={"ok": True, "paused": True})


@sentinel_router.post("/resume")
def post_resume(request: Request):
    denied = _require_owner(request)
    if denied is not None:
        return denied
    store = _store(request)
    if store is None:
        return _unavailable()
    return _call(store.resume, default={"ok": True, "paused": False})
