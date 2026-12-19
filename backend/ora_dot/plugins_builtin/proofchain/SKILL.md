# PROOFCHAIN v2.1 — plugin pointer

Mechanism only. The rules live in one place: the `proofchain`
registry skill prompt (backend/ora_dot/skills/proofchain.json),
on top of Master Instructions. Do not copy the rules here —
two copies drift apart.

- `verifier.py` — stdlib-only, local, no network; the only
  file write is append_ledger, to the path the caller names:
  validate_ledger, symbol_exists, should_stop,
  valid_artifact_id, read_ledger, select_verifier,
  adoption_verdict, rollback_plan, resolve_disagreement,
  check_budget, validate_override, downgrade_state,
  claim_file/release_file, append_ledger, make_artifact_id.
- Ledger: data/proofchain/ledger.jsonl (append-only,
  hash-chained).
- Adoption test: tests/test_proofchain_adoption.py (7
  scenarios). SkillSpector scan gate applies on install.
- Tests prove the mechanisms, not model behaviour; PROVEN for
  the skill itself needs a real run on screen.
