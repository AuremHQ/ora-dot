"""Desktop shell API — global hotkey, tray, always-on-top pin.

Routes (all under /api/desktop):
  GET    /status            — hotkeys + pin + whether the tray companion
                              has checked in recently (no secrets, no paths)
  GET    /settings          — the stored hotkey settings (same payload)
  PUT    /settings          — change the hotkeys (desktop only; a bad
                              hotkey is rejected and the old value stays)
  GET    /pin               — the stored pin state
  POST   /pin               — set the pin (desktop only)
  POST   /heartbeat         — the tray companion's check-in (desktop
                              only); records which hotkeys it actually
                              registered

The state lives in <data_dir>/desktop-state.json (see ora_dot.desktop)
— no database migration. The companion polls /status and applies the
pin to the Dot browser window; the web UI polls /status and says
plainly when the companion is not running.

Nothing here sends a message or approves anything: a hotkey only
opens a page, and the pin only moves a window.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import access, audit, desktop
from ..config import Settings
from ..database import Database


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _desktop_only(request: Request, what: str):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": f"{what} is only possible on this computer"},
            status_code=403,
        )
    return None


def _audit(request: Request, action: str, detail: str):
    audit.log_event(_db(request), actor=access.request_actor(request),
                    kind="desktop", action=action, target="", detail=detail,
                    status="ok")


desktop_router = APIRouter()


class SettingsUpdate(BaseModel):
    hotkey: str | None = None
    ptt_hotkey: str | None = None


class PinUpdate(BaseModel):
    pinned: bool


class Heartbeat(BaseModel):
    hotkey: str = ""
    ptt_hotkey: str = ""


@desktop_router.get("/api/desktop/status")
def get_status(request: Request):
    return desktop.public_status(
        desktop.load_state(_settings(request).data_dir))


@desktop_router.get("/api/desktop/settings")
def get_settings(request: Request):
    return desktop.public_status(
        desktop.load_state(_settings(request).data_dir))


@desktop_router.put("/api/desktop/settings")
def update_settings(body: SettingsUpdate, request: Request):
    denied = _desktop_only(request, "changing the hotkeys")
    if denied is not None:
        return denied
    try:
        state, changed = desktop.update_settings(
            _settings(request).data_dir,
            hotkey=body.hotkey, ptt_hotkey=body.ptt_hotkey)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)},
                            status_code=400)
    if changed:
        _audit(request, "settings_updated",
               f"hotkeys changed: {', '.join(changed)}")
    out = desktop.public_status(state)
    out["changed"] = changed
    return out


@desktop_router.get("/api/desktop/pin")
def get_pin(request: Request):
    return desktop.public_status(
        desktop.load_state(_settings(request).data_dir))


@desktop_router.post("/api/desktop/pin")
def set_pin(body: PinUpdate, request: Request):
    denied = _desktop_only(request, "changing the window pin")
    if denied is not None:
        return denied
    state = desktop.set_pinned(_settings(request).data_dir, body.pinned)
    _audit(request, "pin_set",
           f"always-on-top {'on' if body.pinned else 'off'}")
    return desktop.public_status(state)


@desktop_router.post("/api/desktop/heartbeat")
def heartbeat(body: Heartbeat, request: Request):
    denied = _desktop_only(request, "the companion heartbeat")
    if denied is not None:
        return denied
    state = desktop.record_heartbeat(
        _settings(request).data_dir,
        hotkey=body.hotkey, ptt_hotkey=body.ptt_hotkey)
    return desktop.public_status(state)
