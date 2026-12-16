"""Forged-skills API (F1): list / register / enable / disable / delete
/ route. Settings shows the list with disable + delete; registration
goes through the same gates as the registry (shape, whitelist P4,
injection P13, duplicate name) — a refused skill is a plain 422 with
the reason, never a half-registered row.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .manifest import ManifestError
from .registry import RegistryError, SkillRegistry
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
        entry = _registry(request).register(
            manifest, forge_cost=float(body.get("forge_cost", 0) or 0))
    except (ManifestError, RegistryError) as exc:
        return _refused(exc)
    collisions = skill_router.find_collisions(_registry(request), entry)
    return {"skill": entry, "collisions": collisions}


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


@router.post("/api/forge/route")
async def route_forged_skill(request: Request):
    body = await request.json()
    text = str(body.get("text", ""))
    return {"candidates": skill_router.route(_registry(request), text)}
