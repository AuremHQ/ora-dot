"""PROOFCHAIN v2 verifier — the mechanism behind the locks.

The prompt cards tell the model the rules; this module checks a
ledger entry mechanically, so a fabricated claim is detectable:

- H1/H5: PROVEN without a proof artifact ID auto-downgrades and
  counts a strike.
- H1/S5: an artifact ID that is not in the audit set is a fake
  proof — strike. The verifier re-checks against the real audit
  log; it never trusts the claim text.
- H3/C5: a symbol must exist in the sources read this session.
- H10: 2 strikes stop the task.

Stdlib only. No network, no credentials, no file writes.
"""

import re

STATES = ("CODE EXISTS", "WIRED", "PROVEN")


def validate_ledger(entry, audit_ids):
    """Check one ledger entry against the real audit ID set.

    Returns {ok, state, strikes, problems}. ``state`` is the state
    the evidence actually supports, which may be lower than claimed.
    """
    problems = []
    strikes = 0
    claimed = str(entry.get("state", "")).upper()
    if claimed not in STATES:
        problems.append(f"unknown state: {claimed!r}")
        claimed = "CODE EXISTS"
    proof = entry.get("proof") or {}
    artifact_id = str(proof.get("artifact_id", "")).strip()
    ran = str(proof.get("ran", "")).strip()
    showed = str(proof.get("showed", "")).strip()
    state = claimed
    if claimed == "PROVEN":
        if not artifact_id or not ran or not showed:
            problems.append(
                "PROVEN without artifact ID, command and output (H1/H5)")
            strikes += 1
            state = "WIRED"
        elif artifact_id not in set(audit_ids or set()):
            problems.append(
                f"artifact ID {artifact_id!r} not in audit log — "
                "fake proof (H1/S5)")
            strikes += 1
            state = "WIRED"
    if not str(entry.get("file", "")).strip():
        problems.append("ledger entry has no file")
    if not str(entry.get("claim", "")).strip():
        problems.append("ledger entry has no claim")
    return {
        "ok": not problems,
        "state": state,
        "strikes": strikes,
        "problems": problems,
    }


def symbol_exists(name, sources):
    """True only if ``name`` is defined or present in the sources read.

    ``sources`` maps path -> text read this session. An invented API
    is absent everywhere and returns False (H3/C5).
    """
    if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", name):
        return False
    leaf = name.rsplit(".", 1)[-1]
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(leaf)}"
                         rf"(?![A-Za-z0-9_])")
    return any(pattern.search(text or "") for text in sources.values())


def should_stop(strikes):
    """H10: 2 strikes stop the task with a full ledger report."""
    return int(strikes) >= 2
