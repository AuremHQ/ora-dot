"""Mission Phase 3 — the done-gate (Dec 18).

A task is ``done`` ONLY when all three hold:
1. every acceptance check passed in the verifier's own pass
   (mission_verify — executor self-report counts for nothing),
2. each pass carries evidence {command, exit_code == 0, path} and
   the evidence log file actually exists, and
3. the goal-level verify also ran and passed.

Anything else is ``in_progress`` (not verified yet) or ``failed``
(verified and it broke) with the exact reason. No path in this module
emits a hardcoded "Done" — summaries always say how much is done and
how much is left ("itna hua, itna bacha").
"""

from pathlib import Path


def _evidence_ok(result):
    ev = (result or {}).get("evidence") or {}
    return bool(ev.get("command")) and ev.get("exit_code") == 0 \
        and bool(ev.get("path")) and Path(str(ev["path"])).is_file()


def evaluate_done(acceptance, goal_verify=None):
    """acceptance / goal_verify: mission_verify.verify_acceptance()
    return dicts (or None if that pass never ran).

    Returns {status: done|in_progress|failed, reason, evidence}.
    """
    if not acceptance or not acceptance.get("results"):
        return {"status": "in_progress", "evidence": [],
                "reason": "acceptance verify has not run yet"}
    results = acceptance["results"]
    failed = [r for r in results if r.get("status") != "passed"]
    if failed:
        reason = "; ".join(
            f"{r.get('id')}: exit {r.get('exit_code')} "
            f"{str(r.get('stderr') or '').strip()[:200]}" for r in failed)
        return {"status": "failed", "reason": reason,
                "evidence": [r.get("evidence") for r in results]}
    no_evidence = [r.get("id") for r in results if not _evidence_ok(r)]
    if no_evidence:
        return {"status": "failed", "evidence": [],
                "reason": "passed without usable evidence "
                          f"(command+exit_code+path): {no_evidence}"}
    if not goal_verify or not goal_verify.get("results"):
        return {"status": "in_progress",
                "evidence": [r["evidence"] for r in results],
                "reason": "task checks passed, goal-level verify "
                          "has not run yet"}
    if goal_verify.get("status") != "passed":
        return {"status": "failed",
                "evidence": [r["evidence"] for r in results],
                "reason": "goal-level verify failed: "
                          + str(goal_verify.get("reason") or "")[:300]}
    goal_no_evidence = [r.get("id") for r in goal_verify["results"]
                        if not _evidence_ok(r)]
    if goal_no_evidence:
        return {"status": "failed", "evidence": [],
                "reason": "goal verify passed without usable "
                          f"evidence: {goal_no_evidence}"}
    return {"status": "done", "reason": "",
            "evidence": [r["evidence"] for r in results]
            + [r["evidence"] for r in goal_verify["results"]]}


def checklist_counts(tasks):
    """tasks: [{title, status}] — done counts only status == 'done'
    (which only evaluate_done may grant)."""
    tasks = list(tasks or [])
    done = [t for t in tasks if (t or {}).get("status") == "done"]
    pending = [t for t in tasks if (t or {}).get("status") != "done"]
    return done, pending


def summarize_checklist(tasks):
    """Honest progress line. Never a bare 'Done' while anything is
    pending: '1/4 hua, 3 pending: <titles>'."""
    done, pending = checklist_counts(tasks)
    total = len(done) + len(pending)
    if total == 0:
        return "Kuch nahi hua — checklist khaali hai, 0 pending."
    if not pending:
        return f"Saara kaam hua — {len(done)}/{total} done, 0 pending."
    titles = ", ".join(str(t.get("title") or t.get("id") or "?")
                       for t in pending)
    return (f"Itna hua: {len(done)}/{total} done. "
            f"Itna bacha: {len(pending)} pending — {titles}.")
