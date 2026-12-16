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
                f"trigger collision: {shared} — purani skill ka "
                "task churaana mana hai (P7)"))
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
