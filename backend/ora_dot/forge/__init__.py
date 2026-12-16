"""Skill forge — Dot's self-made skills (Self-Ability Plan v3).

F1: skill template shape + registry + two-stage router neev.
F3: safety hardening — runtime monitor (scan+probe), injection guard,
rollback/kill-switch subtree, trigger guards, router scale (archive +
health), failure taxonomy, metadata scan poora.
F2: forge loop Darja1 core (gap-lock/queue, budget, gates).
"""

from .manifest import ManifestError, validate_manifest
from .registry import RegistryError, SkillRegistry
from .router import cheap_filter, find_collisions, route
from . import (failures, gates, health, injection_guard, lifecycle,
               runtime_monitor, session)
from .loop import FAILURE_KINDS, ForgeLoop

__all__ = [
    "ManifestError", "validate_manifest",
    "RegistryError", "SkillRegistry",
    "cheap_filter", "find_collisions", "route",
    "failures", "gates", "health", "injection_guard", "lifecycle",
    "runtime_monitor", "session", "ForgeLoop", "FAILURE_KINDS",
]
