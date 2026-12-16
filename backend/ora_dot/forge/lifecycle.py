"""Rollback + kill switch subtree + invocation audit (v3, F3, P7).

- Har version ka snapshot registry DB me rehta hai; kharab naya
  version aaye to rollback purana manifest wapas laata hai.
- Kill switch ek skill ko nahi, uske poore subtree ko band karta hai:
  jo skills us par nirbhar hain woh bhi disable — aadha band system
  chup-chaap fail nahi hoga.
- Har invocation ka audit secret-masked hota hai (P7): detail me
  token/key aaye to ledger me mask hokar jayega, asal nahi.
"""

import json
from datetime import datetime, timezone

from .. import secret_shapes
from .manifest import validate_manifest
from .registry import RegistryError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS forged_skill_versions (
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    PRIMARY KEY (name, version)
);
CREATE TABLE IF NOT EXISTS forged_skill_deps (
    name TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    PRIMARY KEY (name, depends_on)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure(registry) -> None:
    with registry._lock:
        registry._conn.executescript(_SCHEMA)
        registry._conn.commit()


def _snapshot(registry, manifest: dict) -> None:
    _ensure(registry)
    with registry._lock:
        registry._conn.execute(
            "INSERT OR REPLACE INTO forged_skill_versions "
            "(name, version, manifest_json, saved_at) VALUES (?, ?, ?, ?)",
            (manifest["name"], manifest["version"],
             json.dumps(manifest), _now()))
        registry._conn.commit()


def register_with_history(registry, manifest_data,
                          forge_cost: float = 0.0) -> dict:
    """Register + pehle version ka snapshot (rollback ki neev)."""
    manifest = validate_manifest(manifest_data)
    entry = registry.register(manifest, forge_cost=forge_cost)
    _snapshot(registry, manifest)
    return entry


def update_skill(registry, manifest_data) -> dict:
    """Naya version: purana snapshot pehle pakka, phir update.
    Snapshot bina update nahi — rollback hamesha mumkin rahega."""
    manifest = validate_manifest(manifest_data)
    current = registry.get(manifest["name"])
    if current is None:
        raise RegistryError(f"unknown skill {manifest['name']!r}")
    _snapshot(registry, _current_manifest(registry, manifest["name"]))
    entry = registry.update_manifest(manifest)
    _snapshot(registry, manifest)
    return entry


def _current_manifest(registry, name: str) -> dict:
    with registry._lock:
        row = registry._conn.execute(
            "SELECT manifest_json FROM forged_skills WHERE name = ?",
            (name,)).fetchone()
    if row is None:
        raise RegistryError(f"unknown skill {name!r}")
    return json.loads(row[0])


def rollback(registry, name: str) -> dict:
    """Sabse recent purana version wapas. Purana version nahi hai to
    saaf RegistryError — jhootha rollback nahi."""
    _ensure(registry)
    current = registry.get(name)
    if current is None:
        raise RegistryError(f"unknown skill {name!r}")
    with registry._lock:
        rows = registry._conn.execute(
            "SELECT version, manifest_json FROM forged_skill_versions "
            "WHERE name = ? AND version != ? ORDER BY saved_at DESC",
            (name, current["version"])).fetchall()
    if not rows:
        raise RegistryError(
            f"skill {name!r} ka purana version nahi hai — "
            "rollback mumkin nahi")
    previous = json.loads(rows[0][1])
    return registry.update_manifest(previous)


def set_dependency(registry, name: str, depends_on: str) -> None:
    """name, depends_on par nirbhar hai (kill subtree ke liye)."""
    _ensure(registry)
    for skill in (name, depends_on):
        if registry.get(skill) is None:
            raise RegistryError(f"unknown skill {skill!r}")
    with registry._lock:
        registry._conn.execute(
            "INSERT OR REPLACE INTO forged_skill_deps "
            "(name, depends_on) VALUES (?, ?)", (name, depends_on))
        registry._conn.commit()


def dependents_subtree(registry, name: str) -> list:
    """name + us par (seedha ya ghuma kar) nirbhar saari skills."""
    _ensure(registry)
    with registry._lock:
        rows = registry._conn.execute(
            "SELECT name, depends_on FROM forged_skill_deps").fetchall()
    children = {}
    for child, parent in rows:
        children.setdefault(parent, []).append(child)
    seen, stack = [], [name]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.append(cur)
        stack.extend(children.get(cur, []))
    return seen


def kill_switch(registry, name: str) -> list:
    """Ek click me poora subtree disable. Returns band hui skills."""
    if registry.get(name) is None:
        raise RegistryError(f"unknown skill {name!r}")
    killed = dependents_subtree(registry, name)
    for skill in killed:
        if registry.get(skill) is not None:
            registry.set_enabled(skill, False)
    return killed


def record_invocation(registry, name: str, ok: bool, detail: str = "",
                      log_fn=None) -> dict:
    """Per-invocation audit (P7), secret-masked. Count bhi badhta hai
    taaki health report (P8) sach bole."""
    entry = registry.record_use(name, ok=ok)
    masked = secret_shapes.mask(detail or "")
    # secret_shapes key=value mask karta hai; Bearer/sk- bhi band karo.
    from ..sandbox_dev_loop import mask_secrets
    masked = mask_secrets(masked)
    if log_fn is not None:
        log_fn(actor="ora-dot", kind="skill_invocation",
               action="ok" if ok else "fail", target=name,
               detail=masked, status="ok" if ok else "fail")
    return entry
