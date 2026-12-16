"""Forged-skills API, F4+F5: Darja 2 card/approve (P2/P9), quota
(P18), feedback (P19), monthly health, capability summary (D9).

Alag module hai taaki F2/F3 lanes ke files se takraav na ho;
forge/api.py sirf is router ko include karta hai.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import darja2, quota
from .learning import LearningError, LearningStore
from .manifest import ManifestError
from .registry import RegistryError

router = APIRouter()


def _registry(request: Request):
    from .api import _registry as base_registry
    return base_registry(request)


def _learning(request: Request) -> LearningStore:
    store = getattr(request.app.state, "forge_learning", None)
    if store is None:
        settings = request.app.state.settings
        store = LearningStore(_registry(request),
                              settings.data_dir / "forge.sqlite3")
        request.app.state.forge_learning = store
    return store


def _skills_root(request: Request):
    return request.app.state.settings.data_dir / "skills-forged"


def _refused(exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": str(exc)})


def _card_from_body(body: dict) -> dict:
    return darja2.build_approval_card(
        manifest_data=body.get("manifest", {}),
        code=str(body.get("code", "")),
        previous_code=str(body.get("previous_code", "")),
        scan=body.get("scan"), test=body.get("test"),
        lint=body.get("lint"))


@router.post("/api/forge/darja2/card")
async def darja2_card(request: Request):
    try:
        return {"card": _card_from_body(await request.json())}
    except (ManifestError, darja2.ApprovalError) as exc:
        return _refused(exc)


@router.post("/api/forge/darja2/approve", status_code=201)
async def darja2_approve(request: Request):
    body = await request.json()
    try:
        card = darja2.approve(_card_from_body(body),
                              approver=str(body.get("approver", "")))
        entry = darja2.register_approved(_registry(request), card)
    except (ManifestError, RegistryError,
            darja2.ApprovalError) as exc:
        return _refused(exc)
    return {"skill": entry, "card": card}


@router.get("/api/forge/quota")
def forge_quota(request: Request):
    return quota.quota_report(_skills_root(request))


@router.post("/api/forge/skills/{name}/cleanup")
def cleanup_forged_skill(name: str, request: Request):
    """Delete = cleanup (P18): registry row + folder/venv dono."""
    try:
        freed = quota.cleanup_skill(_skills_root(request), name)
        _registry(request).delete(name)
    except (quota.QuotaError, RegistryError) as exc:
        return _refused(exc)
    return {"deleted": name, "freed_bytes": freed}


@router.post("/api/forge/skills/{name}/feedback")
async def forged_skill_feedback(name: str, request: Request):
    body = await request.json()
    try:
        return _learning(request).feedback(
            name, ok=bool(body.get("ok", True)),
            text=str(body.get("text", "")))
    except LearningError as exc:
        return _refused(exc)


@router.post("/api/forge/skills/{name}/repair")
async def repair_forged_skill(name: str, request: Request):
    body = await request.json()
    try:
        entry = _learning(request).repair(
            name, body.get("manifest", {}),
            note=str(body.get("note", "")))
    except (LearningError, ManifestError, RegistryError) as exc:
        return _refused(exc)
    return {"skill": entry}


@router.get("/api/forge/health/monthly")
def monthly_health(request: Request, year: int, month: int):
    return {"report": _learning(request).monthly_health(year, month)}


@router.get("/api/forge/capability-summary")
def capability_summary(request: Request):
    return {"card": _learning(request).capability_summary()}
