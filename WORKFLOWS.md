# WORKFLOWS.md — dev, testing, debugging, release

## Dev loop (T1 TDD)
Branch from `main` (never work on main). Failing test first, code, then the gates. Open a DRAFT PR.
```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests/<file>.py -q                 # one file
.venv/bin/python -m pytest -q --ignore=tests/test_installer.py --deselect tests/test_tools.py::test_browser_fallback_available_needs_worker_or_playwright   # what CI runs
cd frontend && npm ci && npm run build && npm run lint && npm run test
./run.sh                                                      # backend on 127.0.0.1:8898 (needs Ollama)
```

## Scaffold gates (same as CI job names)
```bash
python3 -I scripts/scaffold/check_standards.py
ruff check . --output-format concise | python3 -I scripts/scaffold/ratchet.py ruff                     # ruff==0.17.7
mypy backend/ora_dot --ignore-missing-imports --follow-imports=silent --no-error-summary | python3 -I scripts/scaffold/ratchet.py mypy   # mypy==2.4.1
bandit -r backend/ora_dot -ll -q -f json | python3 -I scripts/scaffold/ratchet.py bandit               # bandit==1.9.4
(cd frontend && npm audit --audit-level=high)                                                          # blocking
python3 -m pytest scripts/scaffold/tests -q
```
Lower the number in `.ci-baselines/<name>.txt` in the same PR that reduces findings. Use a clean venv with only the pinned tool so counts match CI.
Baselines were reset to the actual counts on 2026-12-16 (Teji choice A:
ruff 209 then 208 after fixing Sentinel's 6 new findings,
bandit 35) so CI shows the truth instead of
hiding pytest behind legacy lint. From here a baseline may only go
DOWN; raising one needs a fresh explicit decision from Teji, and any
new finding above the baseline fails CI.
Ruff route (2026-12-16, no workflow edit needed): `ruff.toml`
per-file-ignores freeze exactly the 208 legacy findings per file, so
plain `ruff check .` in ci.yml's backend job passes and pytest runs.
`ratchet.py ruff` recounts with `ruff check . --isolated` (ignoring
`ruff.toml`) against the 208 baseline, so any new finding — including
a new instance of a frozen code in the same file — fails scaffold
lint. Fixing findings in a file means removing its codes from
`ruff.toml` and lowering `.ci-baselines/ruff.txt` in the same PR.

## Debugging
Reproduce → isolate → one hypothesis at a time → root cause before fix; stop after 2 failed attempts and report. Design for failure: Ollama not running, provider 429, disk full, no network.

## Release (separate explicit GO from Teji)
Merge GO ≠ release GO. Build and signing: `installer/BUILD.md`, `installer/SIGNING.md`. Verify clean install, upgrade and uninstall on a real Windows PC first (not yet done). Never print secrets.
