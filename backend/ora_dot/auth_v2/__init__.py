"""Phase 1 (V2) users / invite / login.

Standalone package so this lane does not touch access.py,
pairing.py, sessions.py or main.py while Phase 0 is in flight.
Integration steps: docs/auth-v2-phase1-integration.md.
"""

from .service import AuthError, AuthService, ValidationError

__all__ = ["AuthError", "AuthService", "ValidationError"]
