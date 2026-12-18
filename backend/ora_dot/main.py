"""ORA dot server — FastAPI app.

Binds loopback only (127.0.0.1) for the local slice. Serves the built
React frontend from frontend/dist when it exists; otherwise a small
placeholder page that says the frontend is not built yet.
"""

import contextlib
import sqlite3
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import (
    browser,
    google_calendar,
    guard,
    models,
    multiuser,
    offline_resume,
    pairing,
    scheduler,
    sentinel_hooks,
    tokenizer,
    triggers,
)
from .access import DeviceAuthMiddleware
from .api import (
    approvals_router,
    audit_router,
    autopilot_router,
    backup_router,
    bots_router,
    browser_agent_router,
    browser_router,
    chat_router,
    citations_router,
    connectors_router,
    data_router,
    documents_router,
    downloads_router,
    extension_router,
    health_router,
    hello_router,
    integrity_router,
    local_router,
    mcp_router,
    media_router,
    memory_router,
    notes_router,
    notifications_router,
    pairing_router,
    permissions_router,
    playbook_router,
    plugins_router,
    profile_router,
    projects_router,
    prompts_router,
    recall_router,
    scheduler_router,
    settings_router,
    setup_router,
    skills_router,
    tasks_router,
    tools_router,
    triggers_router,
    vault_router,
    voice_router,
)
from .api.desktop import desktop_router
from .api.drop_inbox import drop_inbox_router
from .api.files import files_router
from .api.watched_folders import watched_router
from .auth_shell import register_auth_shell_routes
from .config import settings
from .database import Database
from .demo_invoices import router as demo_invoices_router
from .fix_bot_api import fix_bot_router
from .forge.api import router as forge_router
from .models import OllamaAdapter
from .pwa_icons import pwa_icons_router
from .runs import RunRegistry
from .sentinel_api import sentinel_router
from .skills import load_skills

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"

PLACEHOLDER = """<!doctype html><html><head><meta charset="utf-8"><title>ORA dot</title></head>
<body style="font-family:sans-serif;max-width:640px;margin:60px auto">
<h1>ORA dot</h1><p>Backend is running. The React frontend is not built yet —
run <code>npm run build</code> in <code>frontend/</code>, then reload.</p>
<p>API: <a href="/api/health">/api/health</a> · <a href="/api/audit">/api/audit</a></p>
</body></html>"""




def create_app() -> FastAPI:
    db = Database(settings.db_path)
    # Phase 5: if the owner already set a default model, use it —
    # the owner's choice wins over the environment default.
    owner = pairing.get_owner(db)
    if owner is not None and owner.get("default_model"):
        settings.model = owner["default_model"]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Dot v2: scheduled tasks run on their own when the scheduler
        # is enabled (on by default since P0; ORA_DOT_SCHEDULER=0
        # turns it off, tests force it off). The loop never raises —
        # a failed sweep just tries again next minute. P0: the
        # process guard in scheduler.start_scheduler_loop means a
        # second lifespan entry shares the one running loop instead
        # of starting a duplicate.
        # AR-3: clean old rows that already hold a session cookie or a
        # key=value secret. Reported in the audit log (counts only);
        # never fatal to startup.
        with contextlib.suppress(sqlite3.Error, OSError):
            guard.redact_stored(app.state.db, app.state.settings)
        # Sentinel hooks: one watchlist event if effective config
        # differs from code defaults (allowlisted fields only).
        # Fail-open inside the hook; flag-gated, default OFF.
        sentinel_hooks.observe_startup_config(app)
        # G7 Jarvis: plug local Piper/whisper into the live-voice
        # registry (Rohan Hindi default). No-op, never fatal,
        # when engines/voices are not installed on this PC.
        with contextlib.suppress(Exception):
            from .local_voice import wire_live_engines

            wire_live_engines(settings.data_dir)
        task = None
        poll_task = None
        calendar_task = None
        offline_task = None
        sentinel_task = None
        # Sentinel S1 auto-fix caller: waiting jobs -> model ->
        # RED/GREEN -> DRAFT PR only, never merge. Flag-gated
        # (ORA_DOT_SENTINEL_AUTOFIX=1, default OFF); owner manual
        # POST /api/sentinel/run-once works regardless. Lazy
        # import: a partial deploy without the caller lane must
        # still start the app.
        if getattr(settings, "sentinel_autofix_enabled", False):
            with contextlib.suppress(Exception):
                from .sentinel_caller import (
                    start_sentinel_caller_loop,
                )

                sentinel_task = start_sentinel_caller_loop(
                    app,
                    poll_seconds=settings
                    .sentinel_autofix_poll_seconds)
        if settings.scheduler_enabled:
            task = scheduler.start_scheduler_loop(
                app, poll_seconds=settings.scheduler_poll_seconds)
            # Phase 2 (triggers): the Gmail poll loop rides beside
            # the scheduler loop — same enable flag, same P0
            # single-loop guard. It no-ops when no gmail trigger
            # is enabled or Gmail is not connected.
            poll_task = triggers.start_gmail_poll_loop(
                app, poll_seconds=settings.gmail_poll_seconds)
            # Phase 4 (connected apps): the calendar reminder loop
            # surfaces upcoming Google Calendar events in chat on
            # their own. Same enable flag and single-loop guard;
            # it no-ops while Calendar is not connected.
            calendar_task = google_calendar.start_calendar_reminder_loop(
                app, poll_seconds=settings.calendar_poll_seconds)
            # v2 item 7.3: on Windows, register the real Scheduled
            # Tasks so due tasks fire with the app closed or the PC
            # asleep. Best-effort only — a failure here must never
            # stop the app starting, and on non-Windows it is a
            # no-op. The user can also sync on demand from the
            # Scheduled Tasks pane.
            # Best-effort only — a failure here must never
            # stop the app starting, and on non-Windows it is a
            # no-op.
            with contextlib.suppress(ImportError, OSError, sqlite3.Error):
                from . import windows_scheduler
                if windows_scheduler.is_windows():
                    windows_scheduler.sync_windows_tasks(db)
        # Offline auto-resume: Ollama health poll — offline ->
        # online dikhte hi ruka kaam khud resume, bina user ke
        # kahe. Startup recovery (crash wala running kaam) bhi
        # yahi loop pehle poll par karta hai. Gap3 (2026-12-17):
        # ye scheduler_enabled ke ANDAR tha — scheduler band hote
        # hi queue enqueue hoti rehti thi par drain kabhi nahi.
        # Resume scheduler nahi hai, isliye gate ke bahar.
        offline_task = offline_resume.start_poll_loop(app)
        # Lane A (G25): warm the real Qwen tokenizer in the
        # background so the first turn does not pay the ~0.5 s
        # parse of the 11 MB tokenizer.json. Never blocks startup
        # and never raises — a missing file just leaves the
        # chars/4 estimate in place.
        threading.Thread(
            target=lambda: tokenizer.get_counter(
                settings.data_dir, settings.model),
            daemon=True).start()
        # Load the model now (Phase 3, speed) so the first message
        # does not pay the ~20 s cold load. Same rules: background,
        # never blocks startup, never raises.
        if getattr(settings, "warm_model_on_start", True):
            threading.Thread(
                target=lambda: models.warm_model(settings),
                daemon=True).start()
        try:
            yield
        finally:
            if task is not None:
                scheduler.stop_scheduler_loop(task)
            if poll_task is not None:
                triggers.stop_gmail_poll_loop(poll_task)
            if calendar_task is not None:
                google_calendar.stop_calendar_reminder_loop(calendar_task)
            if offline_task is not None:
                offline_resume.stop_poll_loop(offline_task)
            if sentinel_task is not None:
                from .sentinel_caller import (
                    stop_sentinel_caller_loop,
                )

                stop_sentinel_caller_loop(sentinel_task)
            # Stop the isolated browser worker, if it was started.
            browser.close_worker()

    app = FastAPI(title="ORA dot", version="0.1.0", lifespan=lifespan)
    # CV-4: a 422 never echoes the request body (a posted secret).
    # Sentinel hooks wrap that same handler (observe route+status
    # only) and add unhandled-exception observation; response
    # behaviour is unchanged and both are fail-open/flag-gated.
    sentinel_hooks.install_exception_handlers(app)
    app.state.db = db
    app.state.settings = settings
    # Sentinel hooks: WARNING+ ora_dot log records feed sentinel
    # (no logging setup existed before; uvicorn keeps its own).
    sentinel_hooks.install_logging_handler(settings, db)
    app.state.adapter = OllamaAdapter(settings)
    # P1: one identifiable run per chat turn, with Stop.
    app.state.runs = RunRegistry()
    # Offline auto-resume queue/engine (poll loop lifespan me chalta
    # hai; queue record scheduler band ho tab bhi banta hai taaki
    # restart ke baad kaam yaad rahe).
    offline_resume.make_engine(app)
    # A broken skill file fails startup loudly — it must not ship silently.
    app.state.skills = load_skills()
    # Phase 5: phones over the tunnel / LAN get nothing until paired.
    app.add_middleware(DeviceAuthMiddleware)

    app.include_router(health_router)
    app.include_router(chat_router)
    app.include_router(bots_router)
    app.include_router(playbook_router)
    app.include_router(projects_router)
    app.include_router(prompts_router)
    app.include_router(citations_router)
    app.include_router(tools_router)
    app.include_router(audit_router)
    app.include_router(skills_router)
    app.include_router(memory_router)
    app.include_router(documents_router)
    app.include_router(notes_router)
    app.include_router(browser_router)
    app.include_router(setup_router)
    app.include_router(pairing_router)
    app.include_router(profile_router)
    app.include_router(settings_router)
    app.include_router(autopilot_router)
    app.include_router(approvals_router)
    app.include_router(tasks_router)
    app.include_router(triggers_router)
    app.include_router(scheduler_router)
    app.include_router(extension_router)
    app.include_router(browser_agent_router)
    app.include_router(media_router)
    app.include_router(plugins_router)
    app.include_router(drop_inbox_router)
    app.include_router(files_router)
    app.include_router(watched_router)
    app.include_router(voice_router)
    app.include_router(vault_router)
    app.include_router(notifications_router)
    app.include_router(backup_router)
    app.include_router(downloads_router)
    # Lane G: MCP servers + connectors (Gmail first) + local API.
    app.include_router(mcp_router)
    app.include_router(connectors_router)
    app.include_router(local_router)
    app.include_router(permissions_router)
    app.include_router(integrity_router)
    app.include_router(hello_router)
    app.include_router(recall_router)
    app.include_router(data_router)
    app.include_router(desktop_router)
    # Demo invoice portal — a practice site for the browser agent.
    # Loopback only, demo data only; the browser-use driver allow-lists
    # this exact base URL, and the Playwright worker never opens it.
    app.include_router(demo_invoices_router)
    app.include_router(forge_router)
    # Sentinel S0: owner-only OBSERVE digest/events/pause/resume.
    app.include_router(sentinel_router)
    # Fix Bot status card: owner-only GET /api/fix-bot/status.
    app.include_router(fix_bot_router)
    # Teji's Dot logo as the PWA / home-screen PNG icons
    # (public paths in access.py; must precede the static mount).
    app.include_router(pwa_icons_router())
    # Multi-user v2 wiring: auth_v2 (/auth/*) + admin45 owner-only
    # (/api/admin45/*, adapter over auth_v2) + scoped own-data
    # (/api/me/*). Member confinement lives in access.py middleware.
    # secure_cookie: HTTPS public link par True; plain-HTTP loopback
    # dev par browser Secure cookie gira deta, isliye public_url
    # hone par hi True (tunnel HTTPS hai).
    multiuser.install(
        app, db_path=settings.db_path, data_dir=settings.data_dir,
        secure_cookie=bool(getattr(settings, "public_url", "")),
        trusted_proxies=getattr(settings, "trusted_proxies", ""),
        backup_dir=(getattr(settings, "mu_backup_dir", "")
                    or settings.data_dir / "backups-multiuser"))

    register_auth_shell_routes(app, FRONTEND_DIST, PLACEHOLDER)

    if FRONTEND_DIST.is_dir():
        # P0: index.html is served with Cache-Control: no-cache, so a
        # Windows update (new frontend build) is picked up on the next
        # load instead of serving a stale cached shell. Hashed asset
        # files under /assets keep their default caching.
        class NoCacheIndexStaticFiles(StaticFiles):
            async def get_response(self, path, scope):
                response = await super().get_response(path, scope)
                if path in ("", "index.html"):
                    response.headers["Cache-Control"] = (
                        "no-cache, no-store, must-revalidate")
                return response

        app.mount("/", NoCacheIndexStaticFiles(
            directory=str(FRONTEND_DIST), html=True), name="frontend")
    else:

        @app.get("/", response_class=HTMLResponse)
        def _placeholder():
            return PLACEHOLDER

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "ora_dot.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    main()
