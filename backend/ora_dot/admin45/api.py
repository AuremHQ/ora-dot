"""FastAPI router for the admin panel. NOT wired into main.py here —
Phase 0-3 lanes own main.py right now; integration is one line there:
``app.include_router(build_admin_router(service, current_actor))``
where ``current_actor(request) -> user_id | None`` comes from the
Phase 0-3 session auth. Every mutation requires the CSRF double-submit
header; errors are generic where enumeration matters.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from .hardening import GENERIC_RESET_MESSAGE, csrf_ok
from .service import CHAT_DISCLOSURE, AdminError, AdminService


def build_admin_router(service: AdminService, current_actor) -> APIRouter:
    router = APIRouter(prefix="/api/admin45", tags=["admin45"])

    def actor_or_401(request: Request) -> str:
        actor = current_actor(request)
        if not actor:
            raise AdminError("login required", 401)
        return actor

    def guard_csrf(request: Request) -> None:
        if not csrf_ok(request.cookies.get("csrf_token"),
                       request.headers.get("x-csrf-token")):
            raise AdminError("csrf check failed", 403)

    def handle(fn):
        try:
            return fn()
        except AdminError as e:
            return JSONResponse({"error": str(e)}, status_code=e.status)

    @router.get("/users")
    def users(request: Request):
        return handle(lambda: {"users": service.list_users(
            actor_or_401(request)), "chat_disclosure": CHAT_DISCLOSURE})

    @router.post("/users/invite")
    async def invite(request: Request):
        body = await request.json()
        def go():
            guard_csrf(request)
            return service.invite(actor_or_401(request), body["email"],
                                  body.get("role", "member"))
        return handle(go)

    @router.post("/users/{user_id}/suspend")
    async def suspend(request: Request, user_id: str):
        body = await request.json() if await request.body() else {}
        def go():
            guard_csrf(request)
            return service.suspend(actor_or_401(request), user_id,
                                   body.get("reason", ""))
        return handle(go)

    @router.post("/users/{user_id}/unsuspend")
    def unsuspend(request: Request, user_id: str):
        def go():
            guard_csrf(request)
            return service.unsuspend(actor_or_401(request), user_id)
        return handle(go)

    @router.post("/users/{user_id}/role")
    async def role(request: Request, user_id: str):
        body = await request.json()
        def go():
            guard_csrf(request)
            return service.set_role(actor_or_401(request), user_id,
                                    body["role"])
        return handle(go)

    @router.post("/users/{user_id}/quota")
    async def quota(request: Request, user_id: str):
        body = await request.json()
        def go():
            guard_csrf(request)
            return service.set_quota(actor_or_401(request), user_id,
                                     int(body["quota_bytes"]))
        return handle(go)

    @router.post("/users/{user_id}/reset-password")
    def reset(request: Request, user_id: str):
        def go():
            guard_csrf(request)
            return service.reset_password(actor_or_401(request), user_id)
        return handle(go)

    @router.get("/users/{user_id}/export")
    def export(request: Request, user_id: str):
        return handle(lambda: service.export_user(
            actor_or_401(request), user_id))

    @router.post("/users/{user_id}/delete")
    async def delete(request: Request, user_id: str):
        body = await request.json() if await request.body() else {}
        def go():
            guard_csrf(request)
            return service.delete_user(actor_or_401(request), user_id,
                                       confirm=bool(body.get("confirm")))
        return handle(go)

    @router.get("/users/{user_id}/usage")
    def usage(request: Request, user_id: str):
        return handle(lambda: service.usage(actor_or_401(request), user_id))

    @router.post("/users/{user_id}/chat")
    async def chat(request: Request, user_id: str):
        body = await request.json() if await request.body() else {}
        def go():
            guard_csrf(request)
            return service.read_user_chat(
                actor_or_401(request), user_id,
                reason=body.get("reason", ""),
                disclosure_ack=bool(body.get("disclosure_ack")))
        return handle(go)

    @router.get("/logs")
    def logs(request: Request, actor_id: str = "", action: str = "",
             target_id: str = "", since: str = "", until: str = "",
             limit: int = 200, offset: int = 0):
        return handle(lambda: {"logs": service.list_logs(
            actor_or_401(request), actor_id=actor_id, action=action,
            target_id=target_id, since=since, until=until,
            limit=limit, offset=offset)})

    @router.get("/logs/export")
    def logs_export(request: Request, format: str = "json",
                    action: str = "", target_id: str = ""):
        def go():
            data = service.export_logs(actor_or_401(request), fmt=format,
                                       action=action, target_id=target_id)
            media = "text/csv" if format == "csv" else "application/json"
            return Response(data, media_type=media, headers={
                "Content-Disposition":
                    f"attachment; filename=admin45-logs.{format}"})
        return handle(go)

    @router.post("/recovery-codes")
    def recovery_codes(request: Request):
        def go():
            guard_csrf(request)
            return service.create_recovery_codes(actor_or_401(request))
        return handle(go)

    @router.post("/recovery-drill")
    async def recovery_drill(request: Request):
        body = await request.json()
        def go():
            guard_csrf(request)
            return service.recovery_drill(actor_or_401(request),
                                          body["code"])
        return handle(go)

    @router.post("/password-reset-request")
    async def reset_request(request: Request):
        # Enumeration-safe: same answer whether the email exists or not.
        # (Actual mail sending is Phase 0-3's mailer.)
        await request.json()
        return {"message": GENERIC_RESET_MESSAGE}

    return router
