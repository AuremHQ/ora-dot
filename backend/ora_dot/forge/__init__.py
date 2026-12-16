"""Skill forge — Dot's self-made skills (Self-Ability Plan v3).

Phase F1: skill template shape + registry + two-stage router neev.
Later phases (forge loop, sandbox, probe) build on this; nothing here
executes forged code yet.
"""

from .manifest import ManifestError, validate_manifest
from .registry import RegistryError, SkillRegistry
from .router import cheap_filter, find_collisions, route
from . import gates
from .loop import FAILURE_KINDS, ForgeLoop

__all__ = [
    "ManifestError", "validate_manifest",
    "RegistryError", "SkillRegistry",
    "cheap_filter", "find_collisions", "route",
    "gates", "ForgeLoop", "FAILURE_KINDS",
]
