"""Venv / disk quota for forged skills (Self-Ability v3, F4, P18).

Har forged skill apni jagah leti hai: skill folder + uska venv.
Had saaf hai — per-skill 200 MB, sab skills milakar 5 GB.
Quota full ho to kaam aadha nahi hota: ``check_quota`` ek fail
report deta hai (reason + numbers), caller ruk jata hai. Skill
delete karna = cleanup: folder + venv dono jayein, jagah wapas.
"""

import shutil
from pathlib import Path

PER_SKILL_LIMIT_BYTES = 200 * 1024 * 1024
GLOBAL_LIMIT_BYTES = 5 * 1024 * 1024 * 1024


class QuotaError(ValueError):
    """Unsafe skill name / path for quota operations."""


def _skill_dir(root, name: str) -> Path:
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise QuotaError(f"unsafe skill name {name!r}")
    root = Path(root)
    target = (root / name).resolve()
    if root.resolve() not in target.parents and target != root.resolve():
        raise QuotaError(f"skill path escapes root: {name!r}")
    return root / name


def _dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file() and not item.is_symlink():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def skill_bytes(root, name: str) -> int:
    """Bytes this skill (folder + venv) currently holds."""
    return _dir_bytes(_skill_dir(root, name))


def total_bytes(root) -> int:
    """Bytes all forged skills together hold."""
    return _dir_bytes(Path(root))


def check_quota(root, name: str, add_bytes: int = 0,
                per_skill_limit: int = PER_SKILL_LIMIT_BYTES,
                global_limit: int = GLOBAL_LIMIT_BYTES) -> dict:
    """P18 gate before writing/installing into a skill's venv.

    Returns a report either way; ``ok`` False is the fail report —
    reason (per_skill_quota_full / global_quota_full) + asal numbers,
    taaki user ko sach dikhe, aadha install kabhi na ho.
    """
    mine = skill_bytes(root, name)
    total = total_bytes(root)
    report = {
        "ok": True, "reason": None, "skill": name,
        "skill_bytes": mine, "total_bytes": total,
        "add_bytes": int(add_bytes),
        "per_skill_limit_bytes": per_skill_limit,
        "global_limit_bytes": global_limit,
    }
    if mine + add_bytes > per_skill_limit:
        report.update(ok=False, reason="per_skill_quota_full")
    elif total + add_bytes > global_limit:
        report.update(ok=False, reason="global_quota_full")
    return report


def cleanup_skill(root, name: str) -> int:
    """Delete = cleanup: skill folder + venv hatao, freed bytes batao.
    Pehle se gaya hua skill dobara cleanup = 0, crash nahi."""
    target = _skill_dir(root, name)
    freed = _dir_bytes(target)
    if target.exists():
        shutil.rmtree(target)
    return freed


def quota_report(root) -> dict:
    """Settings/card ke liye pura hisaab."""
    root = Path(root)
    skills = {}
    if root.exists():
        for child in sorted(root.iterdir()):
            if child.is_dir():
                skills[child.name] = _dir_bytes(child)
    return {
        "per_skill_limit_bytes": PER_SKILL_LIMIT_BYTES,
        "global_limit_bytes": GLOBAL_LIMIT_BYTES,
        "total_bytes": sum(skills.values()),
        "skills": skills,
    }
