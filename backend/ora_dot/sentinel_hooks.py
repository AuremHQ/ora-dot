"""Sentinel hooks — fail-open WIRING from the app into Sentinel S0.

Lane B wiring map (exact integration points, verified in this tree):

1. Exception handlers — ``main.create_app`` had exactly ONE handler
   (RequestValidationError -> error_shape, CV-4). Unhandled
   exceptions fell through to Starlette's ServerErrorMiddleware with
   no record anywhere. ``install_exception_handlers(app)`` registers
   the same validation handler (wrapped, observe-only) plus an
   ``Exception`` handler that observes then returns Starlette's
   default plain-text 500 unchanged. HTTPException (404 etc.) is
   deliberately NOT observed: client errors are not bugs and would
   flood the watchlist.
2. Logging — there is NO logging setup in the backend (no
   basicConfig/dictConfig anywhere; uvicorn owns the handlers) and
   exactly one logger call site (agent.LOG turn-timing, INFO).
   ``install_logging_handler`` attaches one WARNING+ handler to the
   ``ora_dot`` logger so future log calls feed sentinel. Uvicorn /
   access logs are NOT fed (gap, see below).
3. Health / watchdog — ``GET /api/health`` (api/__init__.py health())
   always answers status ok; ``ollama_available`` is the real signal.
   installer/watchdog.ps1 polls it every 2 min and restarts Dot, but
   nothing fed sentinel, and app-down time is invisible from inside
   the app. ``observe_health`` is called from health() and emits
   only on the up->down transition (polls must not flood).
4. Tool-run results — ``tools.run_tool`` is the single result path
   for every tool (agent loop, scheduler, browser agent, direct API,
   approval executor all funnel through it; agent.py calls it via
   asyncio.to_thread). The hook observes the final masked result.
   Needs-approval / held / refused results are decisions, not
   errors, and are skipped. ``audit_events=False`` (temporary chat,
   G6) suppresses sentinel exactly like the audit log.
5. Chat runtime failure — agent.py catches OllamaError and returns a
   plain failed reply (no exception reaches the API layer), so
   ``observe_runtime_error`` is called there, persist-gated.
6. CI status — NO source exists in this tree: github.py has
   list_repos/get_repo/scan_repo/set_visibility only, no Actions or
   check-runs call, and nothing polls CI. ``observe_ci_result`` is
   an adapter for a future caller only; it is NOT wired to anything
   and no CI event is faked.
7. Startup config echo/drift — nothing echoed effective config at
   startup (health echoes model/num_ctx/num_gpu only). Known drift
   class: local.env pinning num_ctx below the code default.
   ``observe_startup_config`` runs in the lifespan and emits one
   watchlist event when allowlisted non-secret fields differ from
   code defaults. Owner model choice and local.env overrides show
   up here as "differs from defaults", not as an accusation.

Interface (coordinator: reconcile with Lane A core):
    enabled(settings=None, app=None) -> bool
    get_or_create_store(data_dir, db=None, app=None,
                        store_cls=None) -> store | None
    install_exception_handlers(app) -> None
    install_logging_handler(settings, db=None) -> logging.Handler
    observe_exception(app, request, exc) -> dict | None
    observe_validation_error(app, request, exc) -> dict | None
    observe_health(app, payload) -> dict | None
    observe_tool_result(settings, db, name, result,
                        audit_events=True) -> dict | None
    observe_runtime_error(settings, db, *, component, title,
                          message) -> dict | None
    observe_startup_config(app) -> dict | None
    config_drift(settings) -> dict
    observe_ci_result(settings, db, *, repo, workflow, conclusion,
                      reproduced=False) -> dict | None

Rules:
- FAIL-OPEN: every observe_* returns the core ingest dict, or None
  (disabled / skipped / deduped / any failure). Nothing here raises
  into the app, chat, a tool call, or a logging caller. Hooks never
  log (that would recurse into the logging handler).
- OBSERVE-ONLY: hooks never fix, merge, shell, or call the network.
  They only call ``SentinelStore.ingest`` (Lane A core, unedited).
- Direct-measurement hooks (health probe, CI conclusion, startup
  config measurement, 3x same tool failure streak) are the
  reproduction + confirmation: they can create a waiting job.
  Exception/log reports alone are NOT reproduction: watchlist.
  Observe-only either way: a job waits, nothing is fixed.
- NO SECRETS in events: events are built from allowlisted fields
  only — never request body/headers/query, never tool args. Free
  text (exception / error / log message) is scrubbed with
  audit.redact plus provider-token shapes and truncated, and the
  core scrubs again before persisting.
- ONE store per data_dir, shared with sentinel_api through
  ``app.state.sentinel_store`` + this registry: two store objects
  on one state file would overwrite each other's records.
- Flag: ``settings.sentinel_hooks_enabled`` (env
  ORA_DOT_SENTINEL_HOOKS), default OFF per repo rule "new flags
  default OFF". The owner sentinel API (digest/pause/resume/events)
  is NOT gated by this flag; only automatic feeding is.
- Duplicate identical events are suppressed in-hook for 60 s
  (health: transition-only) so a failure loop cannot fsync the
  state file per occurrence; the core still dedupes by fingerprint
  across windows/restarts.
"""

import contextlib
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

from . import audit

try:  # Lane A core; absent core must never break the app.
    from .sentinel import SentinelStore
except Exception:  # noqa: BLE001
    SentinelStore = None

_DEDUPE_SECONDS = 60.0
_DEDUPE_CAP = 512
_TEXT_CAP = 500
# audit.redact covers key=value / Bearer / cookie shapes; a bare
# provider key in free text (exception quoting a log line) needs
# these shapes too. Same set sentinel_api scrubs with.
_SECRET_SHAPE = re.compile(
    r"(?i)(\b(?:key|token|secret|password|passwd)\s*[:=]\s*)\S+"
    r"|\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|odd_[A-Za-z0-9_-]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b")
_REDACTED = "[REDACTED]"

_lock = threading.Lock()
_stores: dict = {}          # resolved data_dir str -> SentinelStore
_recent: dict = {}          # dedupe key -> monotonic ts
_health_down: dict = {}     # resolved data_dir str -> bool
_tool_streak: dict = {}     # (data_dir, tool, error) -> consecutive count
_local = threading.local()  # logging re-entry guard


def _scrub_text(value, cap=_TEXT_CAP):
    # The whole key=value pair goes, key name included: leaving
    # "token=[REDACTED]" would trip the core blacklist (secrets
    # area) and escalate an ordinary failure to report-only.
    text = _SECRET_SHAPE.sub(_REDACTED,
                             audit.redact(str(value or "")))
    return text[:cap]


def enabled(settings=None, app=None) -> bool:
    if settings is None and app is not None:
        settings = getattr(getattr(app, "state", None), "settings", None)
    return bool(getattr(settings, "sentinel_hooks_enabled", False))


class _AuditAdapter:
    """audit_log for the core: one real audit row per call,
    whichever calling shape the core uses. Never raises into the
    core. (Moved here from sentinel_api so hooks and the API build
    the shared store identically; sentinel_api re-exports it.)"""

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

    log_event = __call__
    record = __call__
    log = __call__
    append = __call__


def get_or_create_store(data_dir, db=None, app=None,
                        store_cls=None):
    """The one SentinelStore for ``data_dir`` (see module rules).
    An injected ``app.state.sentinel_store`` always wins. Returns
    None when the core is absent or construction fails."""
    try:
        if app is not None:
            injected = getattr(app.state, "sentinel_store", None)
            if injected is not None:
                return injected
        key = str(Path(data_dir).resolve())
        with _lock:
            store = _stores.get(key)
            if store is None:
                # store_cls lets sentinel_api pass its own
                # SentinelStore reference (its monkeypatch seam in
                # tests); default is this module's core import.
                cls = store_cls or SentinelStore
                if cls is None:
                    return None
                store = cls(Path(data_dir),
                            audit_log=_AuditAdapter(db))
                _stores[key] = store
        if app is not None:
            with contextlib.suppress(Exception):
                app.state.sentinel_store = store
        return store
    except Exception:  # noqa: BLE001 — fail-open
        return None


def _emit(event, *, settings=None, db=None, app=None,
          reproduced=False, confirmation_source="",
          dedupe_seconds=_DEDUPE_SECONDS):
    """Single funnel into the core. Never raises."""
    try:
        if not enabled(settings, app):
            return None
        if settings is None and app is not None:
            settings = getattr(app.state, "settings", None)
        if db is None and app is not None:
            db = getattr(app.state, "db", None)
        data_dir = getattr(settings, "data_dir", None)
        if data_dir is None:
            return None
        clean = {
            "error_class": _scrub_text(event.get("error_class"), 40),
            "kind": _scrub_text(event.get("kind"), 80),
            "component": _scrub_text(event.get("component"), 80),
            "title": _scrub_text(event.get("title"), 200),
            "message": _scrub_text(event.get("message")),
            "severity": _scrub_text(event.get("severity"), 20),
            "source": _scrub_text(event.get("source"), 40),
        }
        if dedupe_seconds:
            key = (str(Path(data_dir).resolve()), clean["error_class"],
                   clean["kind"], clean["component"], clean["title"],
                   clean["message"])
            now = time.monotonic()
            with _lock:
                last = _recent.get(key)
                if last is not None and now - last < dedupe_seconds:
                    return None
                if len(_recent) >= _DEDUPE_CAP:
                    _recent.clear()
                _recent[key] = now
        store = get_or_create_store(data_dir, db=db, app=app)
        if store is None:
            return None
        return store.ingest(clean, reproduced is True,
                            confirmation_source or None)
    except Exception:  # noqa: BLE001 — fail-open, never log here
        return None


# ---- exception handlers -------------------------------------------------

def _route_label(request):
    route = None
    with contextlib.suppress(Exception):
        route = request.scope.get("route")
    path = getattr(route, "path", None)
    # Route TEMPLATE only ("/api/x/{id}"), never the raw URL path or
    # query: either can carry a token.
    return str(path) if path else "unmatched"


def observe_exception(app, request, exc):
    return _emit(
        {"error_class": "runtime", "kind": "unhandled_exception",
         "component": _route_label(request),
         "title": f"Unhandled {type(exc).__name__} on "
                  f"{getattr(request, 'method', '?')} "
                  f"{_route_label(request)}",
         "message": f"{type(exc).__name__}: {exc}",
         "severity": "error", "source": "exception_handler"},
        app=app)


def observe_validation_error(app, request, exc):
    # Status + route only. The body is never read here (CV-4).
    return _emit(
        {"error_class": "runtime", "kind": "validation_error",
         "component": _route_label(request),
         "title": f"422 validation error on "
                  f"{getattr(request, 'method', '?')} "
                  f"{_route_label(request)}",
         "message": "request validation failed (422); repeated "
                    "422s on one route can mean frontend/backend "
                    "drift",
         "severity": "warning", "source": "exception_handler"},
        app=app)


def install_exception_handlers(app) -> None:
    """Register validation (CV-4 shape preserved) + unhandled-
    exception observation. Response behaviour is unchanged."""
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import PlainTextResponse

    from . import error_shape

    async def _validation(request, exc):
        observe_validation_error(app, request, exc)
        return await error_shape.validation_error_handler(request, exc)

    async def _unhandled(request, exc):
        observe_exception(app, request, exc)
        # Starlette's default 500 body, byte-identical. The
        # ServerErrorMiddleware still re-raises for uvicorn/TestClient
        # exactly as it did without this handler.
        return PlainTextResponse("Internal Server Error",
                                 status_code=500)

    app.add_exception_handler(RequestValidationError, _validation)
    app.add_exception_handler(Exception, _unhandled)


# ---- logging --------------------------------------------------------------

class _SentinelLogHandler(logging.Handler):
    _sentinel_hooks = True

    def __init__(self, settings, db=None):
        super().__init__(level=logging.WARNING)
        self._settings = settings
        self._db = db

    def emit(self, record):
        if getattr(_local, "in_emit", False):
            return
        _local.in_emit = True
        try:
            # logging must not break caller
            with contextlib.suppress(Exception):
                message = record.getMessage()
                if record.exc_info and record.exc_info[0] is not None:
                    message = f"{message} ({record.exc_info[0].__name__})"
                _emit(
                    {"error_class": "runtime", "kind": "log",
                     "component": record.name,
                     "title": f"{record.levelname} log from {record.name}",
                     "message": message,
                     "severity": record.levelname.lower(),
                     "source": "logging"},
                    settings=self._settings, db=self._db)
        finally:
            _local.in_emit = False


def install_logging_handler(settings, db=None):
    """Attach the WARNING+ sentinel handler to the ``ora_dot``
    logger, once. Re-installing updates settings/db on the same
    handler instead of stacking duplicates per create_app()."""
    logger = logging.getLogger("ora_dot")
    for handler in logger.handlers:
        if getattr(handler, "_sentinel_hooks", False):
            handler._settings = settings
            handler._db = db
            return handler
    handler = _SentinelLogHandler(settings, db)
    logger.addHandler(handler)
    return handler


# ---- health / watchdog feed ---------------------------------------------

def observe_health(app, payload):
    """Emit only on the ollama up->down transition. The watchdog
    polls /api/health every 2 min; every poll ingesting would grow
    the duplicate counter and fsync state for no new information.
    Recovery is recorded as state only (no event)."""
    try:
        if not enabled(app=app) or not isinstance(payload, dict):
            return None
        settings = getattr(app.state, "settings", None)
        key = str(Path(settings.data_dir).resolve())
        down = payload.get("ollama_available") is False
        with _lock:
            was_down = _health_down.get(key, False)
            _health_down[key] = down
        if not down or was_down:
            return None
        return _emit(
            {"error_class": "health", "kind": "health",
             "component": "health",
             "title": "Health check: Ollama unavailable",
             "message": "ollama_available=False "
                        f"model={payload.get('model', '')} "
                        f"ollama_url={payload.get('ollama_url', '')}",
             "severity": "error", "source": "health"},
            app=app, reproduced=True, confirmation_source="health", dedupe_seconds=0)
    except Exception:  # noqa: BLE001 — health must never break
        return None


# ---- tool-run results -----------------------------------------------------

def observe_tool_result(settings, db, name, result, audit_events=True):
    """Observe one final (already secret-masked) tools.run_tool
    result. Only real failures; approval/held/refused are decisions.
    Tool ARGS are never passed here and never enter the event."""
    try:
        if not audit_events or not isinstance(result, dict):
            return None
        if result.get("ok") is not False:
            with _lock:
                for k in [k for k in _tool_streak if k[1] == str(name)]:
                    del _tool_streak[k]
            return None
        if result.get("held_for_review") or result.get("refused_by"):
            return None
        error = str(result.get("error") or "")
        if result.get("approval_id") and "needs approval" in error:
            return None
        key = (str(getattr(settings, "data_dir", "")), str(name), error[:200])
        with _lock:
            _tool_streak[key] = _tool_streak.get(key, 0) + 1
            streak = _tool_streak[key]
        if streak == 2:
            return None  # counted toward streak, store not flooded
        return _emit(
            {"error_class": "tool", "kind": "tool_failure",
             "component": str(name),
             "title": f"Tool failed: {name}",
             "message": error or f"tool {name} returned ok=False "
                                 "without an error message",
             "severity": "error", "source": "tool"},
            settings=settings, db=db, reproduced=streak >= 3, confirmation_source="tool", dedupe_seconds=0)
    except Exception:  # noqa: BLE001 — chat must never break
        return None


def observe_tool_rounds_exhausted(settings, db, *, tools_ran):
    """Agent burned every tool round without answering (Dec 16
    screenshot). This is a reproduced, tool-confirmed failure, so
    it becomes a WAITING job — the draft-fix lane input — instead
    of vanishing into a dead-end chat reply. Observe/draft only:
    no code is touched here."""
    return _emit(
        {"error_class": "tool", "kind": "tool_rounds_exhausted",
         "component": "agent",
         "title": "Tool rounds exhausted before answer",
         "message": (f"agent used all tool rounds "
                     f"({tools_ran} tool call(s) ran) and still "
                     f"had no answer; batch/continuation needed"),
         "severity": "error", "source": "tool"},
        settings=settings, db=db, reproduced=True,
        confirmation_source="tool", dedupe_seconds=0)


def observe_runtime_error(settings, db, *, component, title, message):
    return _emit(
        {"error_class": "runtime", "kind": "runtime_error",
         "component": component, "title": title, "message": message,
         "severity": "error", "source": "runtime"},
        settings=settings, db=db)


# ---- startup config echo / drift ------------------------------------------

# Allowlist ONLY. Secrets (google_client_secret, github_token),
# paths (data_dir, workdir, browser_executable, drop_inbox_folder,
# mu_backup_dir) and public_url/trusted_proxies never enter an event.
_DRIFT_FIELDS = ("model", "num_ctx", "num_ctx_explicit", "host",
                 "port", "ollama_url", "browser_engine",
                 "browser_driver", "scheduler_enabled", "mcp_enabled",
                 "warm_model_on_start", "keep_alive", "num_gpu")


def config_drift(settings) -> dict:
    """{field: {value, default}} for allowlisted fields differing
    from code defaults. Pure; never raises."""
    try:
        from .config import Settings
        defaults = Settings()
        drift = {}
        for field in _DRIFT_FIELDS:
            value = getattr(settings, field, None)
            default = getattr(defaults, field, None)
            if value != default:
                drift[field] = {
                    "value": (_scrub_text(value, 120)
                              if isinstance(value, str) else value),
                    "default": (_scrub_text(default, 120)
                                if isinstance(default, str)
                                else default)}
        return drift
    except Exception:  # noqa: BLE001
        return {}


def observe_startup_config(app):
    try:
        if not enabled(app=app):
            return None
        settings = getattr(app.state, "settings", None)
        drift = config_drift(settings)
        if not drift:
            return None
        detail = "; ".join(
            f"{f}={d['value']} (default {d['default']})"
            for f, d in sorted(drift.items()))
        return _emit(
            {"error_class": "runtime", "kind": "config_drift",
             "component": "startup",
             "title": "Startup config differs from code defaults",
             "message": detail,
             "severity": "warning", "source": "startup"},
            app=app, reproduced=True, confirmation_source="config", dedupe_seconds=0)
    except Exception:  # noqa: BLE001 — startup must never break
        return None


# ---- CI adapter (NO source wired in this tree) ------------------------------

def observe_ci_result(settings, db, *, repo, workflow, conclusion,
                      reproduced=False):
    """Adapter for a future CI caller. Nothing in this tree calls
    this: github.py has no Actions/check-runs endpoint and no CI
    poller exists. ``reproduced=True`` may only be passed by a
    caller that independently reran/confirmed the failure — that is
    the one hook path that can create a job, by design of the core
    gate (reproduced + confirmation_source='ci')."""
    if str(conclusion).strip().lower() in ("success", "neutral",
                                           "skipped", ""):
        return None
    return _emit(
        {"error_class": "ci", "kind": "ci_failure",
         "component": str(workflow),
         "title": f"CI {conclusion}: {workflow} ({repo})",
         "message": f"workflow {workflow} on {repo} concluded "
                    f"{conclusion}",
         "severity": "error", "source": "ci"},
        settings=settings, db=db, reproduced=True,
        confirmation_source="ci", dedupe_seconds=0)


def _reset_for_tests() -> None:
    """Clear registry/dedupe/health state and detach the log
    handler. Tests only; production state is per-process."""
    with _lock:
        _stores.clear()
        _recent.clear()
        _health_down.clear()
        _tool_streak.clear()
    logger = logging.getLogger("ora_dot")
    for handler in list(logger.handlers):
        if getattr(handler, "_sentinel_hooks", False):
            logger.removeHandler(handler)


class SentinelHooks:
    """Direct-store adapter (acceptance/manual feed). Same gate
    semantics as the app wiring: exception/log = watchlist;
    health/CI/config measurement and 3x tool streak = waiting job.
    Fail-open: never raises, never claims an unstored job."""

    def __init__(self, store):
        self._store = store
        self._streaks = {}

    def _ingest(self, event, reproduced=False, source=""):
        try:
            clean = {k: _scrub_text(v, 500) if isinstance(v, str) else v
                     for k, v in event.items()}
            return self._store.ingest(clean, reproduced is True,
                                      source or None)
        except Exception:  # noqa: BLE001
            return {"disposition": "ignored", "action": "none",
                    "state": "WIRED"}

    def on_exception(self, exc, context=None):
        name = type(exc).__name__ if exc is not None else "Unknown"
        return self._ingest({
            "error_class": "runtime", "kind": "exception",
            "component": str(context or "runtime"),
            "title": f"Exception {name}: {exc}",
            "message": f"{name}: {exc}", "source": "exception"})

    def on_log_error(self, message, level="error", logger=None):
        return self._ingest({
            "error_class": "log", "kind": "log",
            "component": str(logger or "log"),
            "title": f"Log {level}: {message}",
            "message": str(message), "source": "logging",
            "severity": str(level)})

    def on_health_fail(self, check, detail="", status_code=None):
        if not str(check or "").strip():
            return {"disposition": "ignored", "action": "none",
                    "state": "WIRED"}
        return self._ingest({
            "error_class": "health", "kind": "health",
            "component": str(check),
            "title": f"Health check failed: {check} {detail}",
            "message": f"{check} {detail} status={status_code}",
            "source": "health"}, reproduced=True, source="health")

    def on_tool_result(self, tool, ok, error=None):
        if ok:
            self._streaks = {k: v for k, v in self._streaks.items()
                             if k[0] != str(tool)}
            return {"disposition": "ok", "action": "none",
                    "state": "WIRED"}
        key = (str(tool), str(error or "")[:200])
        self._streaks[key] = self._streaks.get(key, 0) + 1
        return self._ingest({
            "error_class": "tool", "kind": "tool_failure",
            "component": str(tool),
            "title": f"Tool failed: {tool} {error or ''}",
            "message": str(error or f"tool {tool} failed"),
            "source": "tool"},
            reproduced=self._streaks[key] >= 3, source="tool")

    def on_ci_red(self, workflow, detail="", run_id=None,
                  failed_tests=None):
        if not str(workflow or "").strip():
            return {"disposition": "ignored", "action": "none",
                    "state": "WIRED"}
        tests = ", ".join(str(t) for t in (failed_tests or []))
        return self._ingest({
            "error_class": "ci", "kind": "ci_failure",
            "component": str(workflow),
            "title": f"CI red: {workflow} {detail}",
            "message": f"{workflow} {detail} {tests}",
            "source": "ci"}, reproduced=True, source="ci")

    def on_config_drift(self, key, expected, actual):
        if str(expected) == str(actual):
            return {"disposition": "ok", "action": "none",
                    "state": "WIRED"}
        return self._ingest({
            "error_class": "config", "kind": "config_drift",
            "component": "startup",
            "title": f"Config drift: {key} expected {expected} "
                     f"actual {actual}",
            "message": f"{key}: expected={expected} actual={actual}",
            "source": "startup"}, reproduced=True, source="config")
