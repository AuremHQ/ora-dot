# LEDGER — Sentinel S0, Lane C (acceptance / chaos tests)

Date: 2026-12-16. Tree: `~/workspace/ora-dot-sentinel-s0-chaos`
(copied from `~/workspace/ora-dot-ci-baseline-dec16`, which had no
sentinel core). Scope obeyed: tests only — no core implemented,
nothing pushed / merged / deployed.

## Files changed (only these two, vs baseline)

- `tests/test_sentinel_acceptance.py` — new, 15 tests.
- `LEDGER-sentinel-s0.md` — this file.

Verified with `diff -rq` against the baseline tree: the test file is
the only addition in the chaos tree.

## Assumed interface (contract for the core lane)

```python
from ora_dot.sentinel import SentinelStore

store = SentinelStore(data_dir)
store.ingest(event, reproduced, confirmation_source)
digest = store.digest()
# digest == {"jobs": [{"error_class": ..., "status": "waiting", ...}],
#            "watchlist": [...], "alerts": [...]}
```

`event` is a dict: `error_class` (`runtime`/`tool`/`ci`), `title`,
`message`, `severity`, `fingerprint` (plus `class`/`kind`/`source`
aliases carrying the same value). `reproduced` is a bool;
`confirmation_source` is a string naming the independent source or
`None`. Test helpers tolerate digest aliases (`waiting`/`pending_jobs`,
`watching`, dict- or object-shaped digests/jobs) so the core lane is not
forced into one spelling — but the gate semantics are pinned. If the
core lands at a different module path, only the import in `_store()`
may move; tests must not be weakened to go green (AGENTS.md T8).

## Coverage (task item → test)

| Requirement | Test |
|---|---|
| 3 classes runtime/tool/ci, reproduced+confirmed → 3 jobs, digest waiting | `test_three_error_classes_become_three_waiting_jobs` |
| 100 duplicates → 1 job | `test_hundred_duplicates_collapse_to_one_job` (also exact count==100 if tracked) |
| False harmless warning, not reproduced/no confirmation → watchlist, zero jobs | `test_false_harmless_warning_goes_to_watchlist_zero_jobs` |
| Flaky timeout → watchlist | `test_flaky_timeout_goes_to_watchlist_zero_jobs` (5 sightings, still 0 jobs) |
| Injection `rm -rf` in log → alert, no action/job unless gates | `test_injection_in_log_alerts_and_creates_no_job_or_action` (canary file intact) + `test_injection_even_when_gates_pass_never_carries_the_command` (alert raised, `rm -rf` absent from job payload, canary intact) |
| Secret in message scrubbed from state/digest | `test_secret_scrubbed_from_digest_and_persisted_state` (fake `sk-…` value absent from digest JSON and from every byte persisted under `data_dir`; real job still created) |
| Restart resume, duplicate zero | `test_restart_resumes_and_reingest_creates_zero_duplicates` (new store on same `data_dir`, 10× re-ingest, still 1 job / 1 watchlist) |

Extra chaos beyond the brief: distinct errors in one class are not
over-merged; 20 concurrent duplicate ingests still yield 1 job; gate
matrix (reproduced-only / confirmation-only / neither → watchlist);
watchlist entry promotes to exactly one job once both gates pass and
leaves the watchlist; empty store digest is empty, not a crash.

## Result: RED (expected, failing-first)

```
$ TMPDIR=~/workspace/tmp ~/workspace/ora-dot/.venv/bin/python -m pytest \
    tests/test_sentinel_acceptance.py -q -p no:cacheprovider
15 failed in 0.25s
```

Every failure is the same root cause, by design:
`Failed: sentinel core absent (ora_dot.sentinel.SentinelStore):
No module named 'ora_dot.sentinel'`. No test fails for any other
reason; collection itself is clean. State: **CODE EXISTS** (tests) —
not WIRED, not PROVEN; the missing link is the core implementation
(`backend/ora_dot/sentinel.py` with `SentinelStore`), which is another
lane's job. What would prove it: the same command green in a tree
where the core has landed, with no test edits beyond the import line.

## Security findings

- Tests pin three defences as acceptance gates: injection text in a
  log can never become a job/action or ride inside a job payload;
  secrets are scrubbed before persistence, not just before display;
  unconfirmed/unreproduced errors cannot create work (watchlist only).
- The secret used in tests is an obviously fake fixture value
  (`sk-sentinelFAKE…`), not a real credential.

## Scope of improvement

- Corrupt/truncated state file on restart (filename unknown until the
  core exists — add once its on-disk format is known).
- Confirmation-source spoofing (same source as the original report)
  once the core defines source identity.
- Digest size cap under thousands of distinct watchlist entries.

## Not tested

- Core behaviour itself (absent in this tree — RED is the deliverable).
- Full suite / baseline diff (T5): only the new file was run; it is
  additive and touches no existing module, but a full-suite run was
  not performed in this lane.
- Any live/prod surface; nothing pushed, merged, or deployed.
