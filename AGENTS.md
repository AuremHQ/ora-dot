# AGENTS.md — ORA Dot

Canonical rule set for every human and AI agent here. Read order: this file → `MEMORY.md` → `DECISIONS.md` → `WORKFLOWS.md`. Machine-enforced rules: `standards.config`.

## 1. What this repo is
ORA Dot: a local-first AI assistant/workspace. Backend: Python 3.12, FastAPI + Uvicorn (`backend/ora_dot/`, port 8898). Frontend: React + TypeScript + Vite (`frontend/`). Also `desktop/`, `extension/`, `installer/` (Windows). Spec: `SPEC.md`; user docs: `README.md`.

## 2. Hard gates (no exceptions)
- No push, merge or release without a clear GO from Teji in chat. A merge GO is not a release GO.
- Never add override markers (`[regression-approved]`, `[bloat-approved]`, `[coverage-approved]`, `# static-grep-ok`, `[docs-only]`, `[no-test-needed]`). CI rejects them.
- No secret VALUES in code, logs, chat, commits or reports. API keys only via the OS keychain; a key goes only to its own provider host.
- `SIM.md` is append-only (self-improvement memory): never rewrite its entries.
- Do not change colours or visual design unless the task is explicitly a design task.
- Do not claim "100% local" if any cloud path exists (`SPEC.md` section 15).
- Model change is Teji's call. Max 4 agents at once.

## 3. Rules that stay (from `SPEC.md` section 4)
1. Audit log of EVERY action — never skipped, never edited. 2. The self-improvement loop stays gated (no weight change ships without approval). 3. Shared improved data holds only local-open-source-model data.
Note: `SPEC.md` section 2 (Teji, Nov 15) lets the app act on its own without per-action approval. That is a product decision; it makes the audit log, path/permission validation and prompt-injection defences load-bearing. Do not widen it silently.

## 4. Engineering rules (T1–T8)
T1 failing test first (red) → green → refactor. T2 unit tests incl. edge cases (0, negative, huge, None, empty, unicode, duplicates, retries). T3 integration through the real API layer (FastAPI TestClient, temp SQLite, Ollama/providers via mock transport; vitest with the api module mocked). T4 abuse tests (path traversal, prompt injection, tool permissions, key leakage, SSRF, rebinding, token replay, spend-cap races, XSS from model output). T5 baseline-diff failing test names against main. T6 attack table. T7 final report ends with: Security findings / Scope of improvement / Not tested. T8 never weaken, skip or delete a test.

## 5. Code standards
Smallest complete change; follow existing architecture; no new dependency without a stated reason. SOLID by review (arch + qa roles). Production-ready: timeouts on every outbound call, bounded retries, clear user-facing errors, structured logs without secrets, graceful degradation (Ollama down, provider 429, disk full), new flags default OFF.

## 6. Accessibility
Real buttons/links, labels, keyboard use, contrast 4.5:1, touch targets 44px, phone-width layout; `<html lang>` and `alt` on images (CI checks lang/alt only; the rest is review).

## 7. The five agent roles
`design → arch → dev → qa → deploy` in `.claude/agents/`. `qa` is a fresh agent that did not write the code. `deploy` means release and runs only on a separate explicit GO.

## 8. CI
Existing: `.github/workflows/ci.yml` (frontend, backend). Added: `.github/workflows/scaffold-gates.yml` (standards, lint, typecheck, security). Legacy findings frozen in `.ci-baselines/` (down only). Commands: `WORKFLOWS.md`.

## 9. Completion report
What changed, real command output, baseline diff, T6 table, T7 lists, what was NOT run. Never say "verified" without real output from the same turn.
