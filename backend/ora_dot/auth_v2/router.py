"""Phase 1 (V2) auth HTTP routes. Not mounted by this lane — the
integrator mounts it in main.py once Phase 0 lands (see
docs/auth-v2-phase1-integration.md). No colours, no frontend here.

Cookie: Secure + HttpOnly + SameSite=Lax, Max-Age = the 14-day
absolute session limit. ``secure_cookie=False`` exists ONLY for a
plain-HTTP local dev box where the browser would drop a Secure
cookie; production (the HTTPS link) must keep the default True.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..client_ip import client_ip_of_request, parse_trusted_proxies
from .service import SESSION_ABSOLUTE, AuthError, AuthService, ValidationError

SESSION_COOKIE = "od_user_session"


class LoginBody(BaseModel):
    name: str
    password: str


class ClaimBody(BaseModel):
    token: str
    name: str
    password: str


class InviteBody(BaseModel):
    role: str = "member"


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str


class ResetRequestBody(BaseModel):
    name: str


class ResetConfirmBody(BaseModel):
    token: str
    new_password: str


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def make_router(svc: AuthService, secure_cookie: bool = True,
                trusted_proxies=()) -> APIRouter:
    # G4: forwarded headers sirf configured tunnel hop se maane
    # jate hain (client_ip.py). Default khaali = kabhi nahi.
    _trusted = parse_trusted_proxies(trusted_proxies)
    router = APIRouter(tags=["auth-v2"])

    def client_ip(request: Request) -> str:
        return client_ip_of_request(request, _trusted)

    def current_user(request: Request):
        # DB-verified on every request: suspend/revoke is instant.
        return svc.verify_session(request.cookies.get(SESSION_COOKIE))

    def set_session_cookie(response: JSONResponse, token: str):
        response.set_cookie(
            SESSION_COOKIE, token,
            max_age=int(SESSION_ABSOLUTE.total_seconds()),
            httponly=True, secure=secure_cookie, samesite="lax", path="/")

    def clear_session_cookie(response: JSONResponse):
        response.delete_cookie(SESSION_COOKIE, path="/", httponly=True,
                               secure=secure_cookie, samesite="lax")

    def require_user(request: Request):
        user = current_user(request)
        if user is None:
            return None, _error(401, "authentication required")
        return user, None

    def require_owner(request: Request):
        user, err = require_user(request)
        if err:
            return None, err
        if user["role"] != "owner":
            # 404, 403 nahi: member ko owner surface ka existence
            # bhi leak nahi hota (roadmap hard rule, leak proof).
            return None, _error(404, "not found")
        return user, None

    @router.post("/auth/invites")
    def create_invite(body: InviteBody, request: Request):
        user, err = require_owner(request)
        if err:
            return err
        try:
            return svc.create_invite(user["id"], role=body.role)
        except ValidationError as e:
            return _error(422, str(e))
        except AuthError as e:
            return _error(403, str(e))

    @router.post("/auth/invite/claim")
    def claim_invite(body: ClaimBody, request: Request):
        try:
            user = svc.claim_invite(body.token, body.name, body.password,
                                    ip=client_ip(request))
            session = svc.login(body.name, body.password,
                                ip=client_ip(request),
                                user_agent=request.headers.get("user-agent", ""))
        except ValidationError as e:
            return _error(422, str(e))
        except AuthError as e:
            return _error(401, str(e))
        response = JSONResponse(content={"user": user})
        set_session_cookie(response, session["token"])
        return response

    @router.post("/auth/login")
    def login(body: LoginBody, request: Request):
        try:
            session = svc.login(
                body.name, body.password, ip=client_ip(request),
                user_agent=request.headers.get("user-agent", ""),
                existing_token=request.cookies.get(SESSION_COOKIE))
        except AuthError as e:
            return _error(401, str(e))
        response = JSONResponse(content={"user": session["user"]})
        set_session_cookie(response, session["token"])
        return response

    @router.post("/auth/logout")
    def logout(request: Request):
        svc.logout(request.cookies.get(SESSION_COOKIE))
        response = JSONResponse(content={"ok": True})
        clear_session_cookie(response)
        return response

    @router.get("/auth/bootstrap-status")
    def bootstrap_status():
        # G6/G3: login page ko sirf itna chahiye — owner set hai ya
        # nahi. Naam/count kabhi nahi (enumeration nahi).
        return {"owner_exists": svc.owner_status()["owner_exists"]}

    @router.get("/auth/me")
    def me(request: Request):
        user, err = require_user(request)
        return err or user

    @router.get("/auth/users")
    def list_users(request: Request):
        user, err = require_owner(request)
        if err:
            return err
        return {"users": svc.list_users(user["id"])}

    @router.post("/auth/users/{user_id}/suspend")
    def suspend(user_id: int, request: Request):
        user, err = require_owner(request)
        if err:
            return err
        try:
            svc.suspend_user(user["id"], user_id)
        except AuthError as e:
            return _error(400, str(e))
        return {"ok": True}

    @router.post("/auth/users/{user_id}/unsuspend")
    def unsuspend(user_id: int, request: Request):
        user, err = require_owner(request)
        if err:
            return err
        try:
            svc.unsuspend_user(user["id"], user_id)
        except AuthError as e:
            return _error(400, str(e))
        return {"ok": True}

    @router.post("/auth/users/{user_id}/reset-link")
    def reset_link(user_id: int, request: Request):
        user, err = require_owner(request)
        if err:
            return err
        try:
            return svc.create_reset_token(user["id"], user_id)
        except AuthError as e:
            return _error(400, str(e))

    @router.post("/auth/password/change")
    def change_password(body: ChangePasswordBody, request: Request):
        user, err = require_user(request)
        if err:
            return err
        try:
            svc.change_password(user["id"], body.current_password,
                                body.new_password)
        except ValidationError as e:
            return _error(422, str(e))
        except AuthError as e:
            return _error(401, str(e))
        # All sessions are revoked, this one included: log in again.
        response = JSONResponse(content={"ok": True})
        clear_session_cookie(response)
        return response

    @router.post("/auth/reset/request")
    def reset_request(body: ResetRequestBody):
        # Same answer whether the name exists or not.
        return svc.request_password_reset(body.name)

    @router.post("/auth/reset/confirm")
    def reset_confirm(body: ResetConfirmBody, request: Request):
        try:
            svc.reset_password(body.token, body.new_password,
                               ip=client_ip(request))
        except ValidationError as e:
            return _error(422, str(e))
        except AuthError as e:
            return _error(401, str(e))
        response = JSONResponse(content={"ok": True})
        clear_session_cookie(response)
        return response

    @router.get("/auth/sessions")
    def list_sessions(request: Request):
        user, err = require_user(request)
        if err:
            return err
        return {"sessions": svc.list_sessions(
            user["id"],
            current_token=request.cookies.get(SESSION_COOKIE))}

    @router.delete("/auth/sessions/{session_id}")
    def revoke_session(session_id: int, request: Request):
        user, err = require_user(request)
        if err:
            return err
        try:
            svc.revoke_session(user["id"], session_id)
        except AuthError as e:
            return _error(404, str(e))
        return {"ok": True}

    return router
