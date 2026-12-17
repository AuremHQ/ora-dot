"""Fix Bot status API (Lane 2) — owner-only read for the chat card.

GET /api/fix-bot/status -> {"events": [recent fix-bot events]}

Owner-only, same two layers as sentinel_api: access.py member
confinement 404s /api/* outside the member allowlist, and this
router re-checks with sentinel_api._require_owner (member -> 404
no existence leak, unauthenticated -> 401, desktop/device pass).
Event text is scrubbed (sentinel_api.scrub) before it leaves —
a fix detail quoting a log line must never echo a secret.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import fix_bot
from .sentinel_api import _require_owner, scrub

fix_bot_router = APIRouter(prefix="/api/fix-bot", tags=["fix-bot"])


@fix_bot_router.get("/status")
def get_status(request: Request):
    denied = _require_owner(request)
    if denied is not None:
        return denied
    try:
        events = fix_bot.recent(limit=10)
    except Exception:  # noqa: BLE001 — card chup rahe, chat na ruke
        return JSONResponse({"events": []})
    return JSONResponse(scrub({"events": events}))
