"""Fix Bot status API — per-user card (Teji Dec 17).

GET /api/fix-bot/status -> {"events": [sirf apne events]}

Gap card sirf usi user ki screen par jahan gap mila: event scope
= actor (user:<id> member ka, owner desktop/device/owner-session
ka). Member ko sirf apne events, owner ko sirf owner-scope —
dusre user ka card kabhi nahi. Unauthenticated -> 401.
Event text scrubbed (sentinel_api.scrub) before it leaves.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import fix_bot
from .access import request_auth_kind, request_user
from .sentinel_api import scrub

fix_bot_router = APIRouter(prefix="/api/fix-bot", tags=["fix-bot"])


def _scope(request: Request):
    """Requesting user ka scope, ya None jab auth hi nahi."""
    user = request_user(request)
    if user is not None:
        if user.get("role") == "owner":
            return "owner"
        return f"user:{user['id']}"
    if request_auth_kind(request) in ("desktop", "device"):
        return "owner"
    return None


@fix_bot_router.get("/status")
def get_status(request: Request):
    scope = _scope(request)
    if scope is None:
        return JSONResponse({"error": "authentication required"},
                            status_code=401)
    try:
        events = [{k: v for k, v in e.items() if k != "scope"}
                  for e in fix_bot.recent(limit=10, scope=scope)]
    except Exception:  # noqa: BLE001 — card chup rahe, chat na ruke
        return JSONResponse({"events": []})
    return JSONResponse(scrub({"events": events}))
