"""X4 scorecard + evaluation harness (Dot 10x10 program, contract v1 §10).

Packages:
  scorecard.dts        load the Dot Task Suite (dev + sealed held-out).
  scorecard.generator  the 12-row scorecard.md generator + verifier.
  scorecard.grading    deterministic-first grading rules.
  scorecard.runs       fixed-seed run records + machine fingerprint.
  scorecard.adapters   BFCL / AgentDojo / LongMemEval benchmark adapters.

Security posture (§3.4): no shell is ever invoked with outside data,
secrets are redacted before any raw file is written, held-out tasks are
gated by role, and every scorecard row must reproduce from its raw file.
"""

__all__ = ["adapters", "dts", "generator", "grading", "runs"]
