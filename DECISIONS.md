# DECISIONS.md — entry point

Decisions already live in `SPEC.md` (section 2 decision, section 4 rules that stay, section 5 out of scope, section 15 still open). They are not copied here. New dated entries go below (newest first).

## 2026-12-15 — Scaffold gates
Decision: add `.github/workflows/scaffold-gates.yml` (standards, lint, typecheck, security). ruff, backend mypy and bandit findings are frozen as counts in `.ci-baselines/` and may only go down; the frontend gets a blocking `npm audit --audit-level=high` (lockfile-based). The existing `.github/workflows/ci.yml` is not edited.
Why: `.github/workflows/ci.yml` backend job is red on main at its ruff step (14 findings under latest ruff, unpinned), so pytest never runs there; fixing the 14 findings touches test files and belongs to its own reviewed PR. Alternatives rejected: editing `.github/workflows/ci.yml`/tests inside a scaffold PR; no pip-audit gate because `requirements.txt` is unpinned (non-deterministic).
Owner: Teji (GO 2026-12-15 12:05 EST).

## Where earlier decisions live
| Topic | Source |
|---|---|
| "Same as you" — acts on its own, approval superseded (Nov 15) | `SPEC.md` section 2 |
| Audit log + gated self-improvement + open-model-only shared data | `SPEC.md` section 4 |
| Out of scope | `SPEC.md` section 5 |
| Stack and layout | `SPEC.md` sections 6–7 |
| Open: license, BYO-key wording, installer, token auth for every request | `SPEC.md` section 15 |
| Browser agent design | `docs/dot-browser-agent-design.md` |
| Local voice | `docs/local-voice-setup.md` |
