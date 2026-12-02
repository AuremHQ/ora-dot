# ORA Dot — Self-Improvement Memory (SIM)

Per the SIM paper (arXiv 2611.18856, Nov 13 2026): one entry
per attempted change, grouped by recurring problem, with the
predicted outcome written BEFORE evaluation and the measured
outcome appended AFTER. Failed attempts are kept — a change
that failed under one model is never silently re-proposed
under the same model. Append-only: entries are never rewritten;
an outcome is a new block appended below the entry.

Rules:
- Read the entry's group (failed first) before proposing a
  change for that problem — see sim.read_group().
- Status: provisional (attempt made, outcome not yet measured),
  kept (measured outcome is good), reverted (attempt failed
  or was undone).
- Model identity is recorded on every entry (model name +
  digest when known). An entry applies only to the model it
  was learned under — see sim.identity_matches().
- A reverted approach is never retried the same way under the
  same model without a new reason — see sim.retry_allowed().
  A new reason must be non-blank after strip().
- The log path is <repo root>/SIM.md, unless ORA_DOT_SIM_PATH
  is set or an explicit path is passed — so tests never write
  here.

