"""Defaults-ON gate — VOICE+VISION pack v1.2, V10 lane.

Rule (Teji GO 2026-12-18 15:56 EST): voice/vision defaults ON sirf Teji ke
explicit GO record par. Env var, config file ya guest ki "haan" se kabhi nahi.
Default hamesha OFF hai jab tak sahi scope wala Teji GO record na mile.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

DEFAULTS_ENABLED = False
REQUIRED_SCOPE = "voice-vision-defaults"
REQUIRED_APPROVER = "Teji"


@dataclass(frozen=True)
class GoRecord:
    approved_by: str
    scope: str
    ts: float = field(default_factory=time.time)
    note: str = ""


class SoakGate:
    """In-memory gate; persistence caller ki zimmedari (audit log mein likho)."""

    def __init__(self) -> None:
        self._go: GoRecord | None = None

    def enable_defaults(self, record: GoRecord) -> bool:
        if record.approved_by != REQUIRED_APPROVER:
            return False
        if record.scope != REQUIRED_SCOPE:
            return False
        self._go = record
        return True

    def defaults_on(self) -> bool:
        # Env/config yahan jaan-boojh kar NAHI padha jata — sirf GO record.
        return self._go is not None

    @property
    def go_record(self) -> GoRecord | None:
        return self._go
