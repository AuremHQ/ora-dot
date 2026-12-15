# MEMORY.md — project knowledge index (single entry point)

Indexes what exists; replaces nothing. Add a line when you add a doc (CI fails on dead links).

## Read order
`AGENTS.md` → this file → `DECISIONS.md` → `WORKFLOWS.md` → `SPEC.md` → `README.md`.

## Core
- `SPEC.md` — spec, decisions (section 2), rules that stay (section 4), out of scope (section 5), phases 1–6, open decisions (section 15)
- `README.md` — run, settings, API, MCP, connectors, trust, skills, browser worker, memory, tests, installer
- `SIM.md` — append-only self-improvement memory
- `llms.txt`, `llms-full.txt`

## Design and ops docs
- `docs/dot-browser-agent-design.md`, `docs/local-voice-setup.md`, `docs/mcp-gmail-local-api.md`, `docs/scheduler-windows-test-plan.md`, `docs/schema.jsonld`

## Windows installer
- `installer/BUILD.md`, `installer/SIGNING.md`, `extension/README.md`

## Stable facts
- Backend on 127.0.0.1:8898 (`run.sh`); default model `qwen3:8b`; Python 3.12; Node version in `.nvmrc`.
- Tests: pytest in `tests/`; frontend vitest in `frontend/`. CI skips `tests/test_installer.py` (needs Windows) and one browser-fallback test (needs Playwright/worker); see the header of `.github/workflows/ci.yml`.
- Phases 0–6 built 2026-11-15 per `SPEC.md`; installer not yet run on a real Windows PC.
