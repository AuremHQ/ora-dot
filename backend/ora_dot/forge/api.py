"""Forged-skills API (F1): list / register / enable / disable / delete
/ route. Settings shows the list with disable + delete; registration
goes through the same gates as the registry (shape, whitelist P4,
injection P13, duplicate name) — a refused skill is a plain 422 with
the reason, never a half-registered row.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .manifest import ManifestError, validate_manifest
from .registry import RegistryError, SkillRegistry
from . import health, lifecycle
from . import router as skill_router

router = APIRouter()

# F4+F5 routes (Darja 2 card P2/P9, quota P18, feedback P19,
# monthly health, capability summary D9) — alag module, yahi wiring.
from .api_f45 import router as _f45_router  # noqa: E402

router.include_router(_f45_router)


def _registry(request: Request) -> SkillRegistry:
    reg = getattr(request.app.state, "forge_registry", None)
    if reg is None:
        settings = request.app.state.settings
        reg = SkillRegistry(settings.data_dir / "forge.sqlite3")
        request.app.state.forge_registry = reg
    return reg


def _refused(exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": str(exc)})


@router.get("/api/forge/skills")
def list_forged_skills(request: Request):
    return {"skills": _registry(request).list()}


@router.post("/api/forge/skills", status_code=201)
async def register_forged_skill(request: Request):
    body = await request.json()
    manifest = body.get("manifest", body)
    try:
        clean = validate_manifest(manifest)
        # P7 poora (F3): trigger collision = register nahi, 422 saaf.
        collisions = skill_router.find_collisions(
            _registry(request), clean)
        if collisions:
            shared = ", ".join(
                f"{c['with']} ({', '.join(c['shared'])})"
                for c in collisions)
            return _refused(RegistryError(
                f"trigger collision: {shared} — stealing an existing skill's "
                "task is not allowed (P7)"))
        entry = lifecycle.register_with_history(
            _registry(request), clean,
            forge_cost=float(body.get("forge_cost", 0) or 0))
    except (ManifestError, RegistryError) as exc:
        return _refused(exc)
    return {"skill": entry, "collisions": []}


@router.post("/api/forge/skills/{name}/enable")
def enable_forged_skill(name: str, request: Request):
    try:
        return {"skill": _registry(request).set_enabled(name, True)}
    except RegistryError as exc:
        return _refused(exc)


@router.post("/api/forge/skills/{name}/disable")
def disable_forged_skill(name: str, request: Request):
    try:
        return {"skill": _registry(request).set_enabled(name, False)}
    except RegistryError as exc:
        return _refused(exc)


@router.delete("/api/forge/skills/{name}")
def delete_forged_skill(name: str, request: Request):
    try:
        _registry(request).delete(name)
    except RegistryError as exc:
        return _refused(exc)
    return {"deleted": name}


@router.post("/api/forge/skills/{name}/kill")
def kill_forged_skill(name: str, request: Request):
    """Kill switch: skill + uska poora subtree disable (F3)."""
    try:
        killed = lifecycle.kill_switch(_registry(request), name)
    except RegistryError as exc:
        return _refused(exc)
    return {"killed": killed}


@router.post("/api/forge/skills/{name}/rollback")
def rollback_forged_skill(name: str, request: Request):
    try:
        return {"skill": lifecycle.rollback(_registry(request), name)}
    except RegistryError as exc:
        return _refused(exc)


@router.post("/api/forge/skills/{name}/archive")
def archive_forged_skill(name: str, request: Request):
    try:
        return {"skill": _registry(request).set_archived(name, True)}
    except RegistryError as exc:
        return _refused(exc)


@router.post("/api/forge/skills/{name}/restore")
def restore_forged_skill(name: str, request: Request):
    try:
        return {"skill": health.restore(_registry(request), name)}
    except RegistryError as exc:
        return _refused(exc)


@router.get("/api/forge/health")
def forged_skills_health(request: Request):
    """Monthly skill-health report (P8)."""
    return health.monthly_health_report(_registry(request))


@router.post("/api/forge/archive-unused")
def archive_unused_forged_skills(request: Request):
    """90 din unused skills archive (P8)."""
    return {"archived": health.archive_unused(_registry(request))}


@router.post("/api/forge/route")
async def route_forged_skill(request: Request):
    body = await request.json()
    text = str(body.get("text", ""))
    return {"candidates": skill_router.route(_registry(request), text)}


# --- F2 forge loop -----------------------------------------------------
# Background Darja1 forge: gap submit, status, opt-out (P9),
# model-yield signal (P11). Generator asal Ollama adapter se banta
# hai; test app.state.forge_loop / forge_generator pehle se rakh
# sakta hai.

def _loop(request: Request):
    loop = getattr(request.app.state, "forge_loop", None)
    if loop is None:
        # Chat bridge wala hi shared instance — alag instance banaya
        # to popup poll ko chat ke job kabhi dikhenge hi nahi (state
        # sirf __init__ me load hota hai; Teji 2026-12-16 17:16).
        from ..forge_bridge import get_loop
        loop = get_loop(
            request.app.state.settings,
            getattr(request.app.state, "adapter", None),
            generator=getattr(request.app.state,
                              "forge_generator", None))
        request.app.state.forge_loop = loop
    return loop


@router.post("/api/forge/jobs", status_code=202)
async def submit_forge_job(request: Request):
    body = await request.json()
    gap_id = str(body.get("gap_id", "")).strip()
    description = str(body.get("description", "")).strip()
    if not gap_id or not description:
        return _refused(RegistryError("gap_id and description are required"))
    deadline = body.get("deadline_seconds")
    job = _loop(request).submit(
        gap_id, description,
        deadline_seconds=float(deadline) if deadline else None,
        source=str(body.get("source", "user")),
        external_text=str(body.get("external_text", "")))
    return {"job": job}


@router.get("/api/forge/jobs")
def forge_jobs_status(request: Request):
    return _loop(request).status()


@router.get("/api/forge/jobs/{job_id}")
def forge_job_status(job_id: str, request: Request):
    job = _loop(request).get(job_id)
    if job is None:
        return JSONResponse(status_code=404,
                            content={"error": "unknown forge job"})
    return {"job": job}


@router.post("/api/forge/opt-out")
async def forge_opt_out(request: Request):
    body = await request.json()
    _loop(request).set_opt_out(bool(body.get("opt_out", True)))
    return {"opt_out": _loop(request).status()["opt_out"]}


@router.post("/api/forge/user-turn")
async def forge_user_turn(request: Request):
    """P11: user turn active ho to forge pause, khatm ho to resume."""
    body = await request.json()
    _loop(request).set_user_turn(bool(body.get("active", False)))
    return {"user_turn_active":
            _loop(request).status()["user_turn_active"]}
