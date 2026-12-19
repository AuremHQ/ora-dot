"""Mission Phase 7 — detailed final report, system-generated (Dec 18).

Har goal ke end par report MODEL nahi likhta — ye module
``.dot/state.json`` (Phase 1) + verify results (Phase 2/3) se report
banata hai. Model ka "Done ho gaya" daava yahan count nahi hota:

- STATUS ``done`` tabhi jab saare tasks done hon, har done task ke
  paas valid evidence citation (path + command + exit_code 0) ho, aur
  diye gaye verify results me koi fail / evidence-log-missing na ho.
  State khud ``done`` bole par ye sach na ho to STATUS ``in_progress``
  rehta hai aur fake-done ki wajah saaf likhi aati hai.
- Report me hamesha: final checklist state, verify results + evidence,
  rounds used/budget, time, failures, artifacts paths (root mile to
  existence bhi system check karta hai), pending/blocked exact, aur
  ``dot resume <goal_id>`` command.
- Output block format:
  ``GOAL: ... | STATUS: ...`` / checklist tick lines /
  ``ROUNDS x/60 | NEXT: ...``

Git baseline tag (goal shuru par rollback ke liye) — design/hook sirf:
``baseline_tag_plan`` plan BANATA hai, kuch execute nahi karta, push
kabhi nahi. Faisla as-is hard gates par: local tag banana reversible
hai (tag delete ho sakta hai) isliye hard gate nahi; tag PUSH public
hai isliye hard gate hai — har mode me approval card. Rollback ka
destructive hissa (reset --hard / overwrite) bhi hamesha user confirm.
Asal tag banana chat-path wiring ka kaam hai (PR description me list).

Stdlib only. Colours untouched, downloads nahi, Sentinel switch ON
nahi kiya, kill-switch as-is, hard gates as-is.
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from .grounding import Citation
from .mission_done_gate import summarize_checklist
from .mission_state import MissionStateError, StateStore, ready_tasks, resume

MARKS = {"done": "✅", "running": "🟡", "pending": "⚪",
         "failed": "❌", "blocked": "⛔"}


class MissionReportError(Exception):
    """Clean, user ko dikhane layak error (raw traceback nahi)."""


# ---------------------------------------------------------------------------
# Git baseline tag — design/hook, asal push kabhi nahi
# ---------------------------------------------------------------------------

def baseline_tag_name(goal_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", str(goal_id or "goal"))
    return f"dot-goal-{safe}-baseline"


def baseline_tag_plan(state: dict, root: str | Path | None = None,
                      head_sha: str | None = None) -> dict:
    """Goal-start baseline tag ka PLAN. Kuch execute nahi hota.

    Local tag = reversible, hard gate nahi. Push = public, hard gate
    (har mode card) — isliye push argv sirf plan me hai, chalega tabhi
    jab user card approve kare. Rollback inspect (diff) safe hai;
    asal restore destructive hai, wo bhi hamesha user confirm.
    """
    if not isinstance(state, dict) or not state.get("goal_id"):
        raise MissionReportError(
            "baseline plan ke liye state me goal_id chahiye.")
    tag = baseline_tag_name(state["goal_id"])
    git = ["git"] + (["-C", str(root)] if root else [])
    target = [head_sha] if head_sha else []
    return {
        "tag": tag,
        "goal_id": state["goal_id"],
        "head_sha": head_sha or "",
        "local_argv": git + ["tag", tag] + target,
        "inspect_argv": git + ["diff", tag, "--stat"],
        "rollback_note": (
            "Rollback restore (reset --hard / files overwrite) "
            "destructive hai — hamesha user confirm, khud kabhi nahi. "
            "Pehle inspect_argv se diff dekho."),
        "push_argv": git + ["push", "origin", tag],
        "local_tag_requires_hard_gate": False,
        "push_requires_hard_gate": True,
        "executed": False,
        "pushed": False,
    }


def record_baseline(store: StateStore, state: dict,
                    root: str | Path | None = None,
                    head_sha: str | None = None) -> dict:
    """Baseline plan state me checkpoint karo — tag/push execute nahi."""
    plan = baseline_tag_plan(state, root=root, head_sha=head_sha)
    state["baseline"] = plan
    store.checkpoint(state, "baseline_planned", plan["tag"])
    return plan


# ---------------------------------------------------------------------------
# Report banana — sirf state + verify sach se
# ---------------------------------------------------------------------------

def _verify_entries(verify_results) -> list[dict]:
    """verify_acceptance dict / unki list / result dicts -> flat list."""
    if not verify_results:
        return []
    if isinstance(verify_results, dict):
        return list(verify_results.get("results") or [])
    entries = []
    for item in verify_results:
        if isinstance(item, dict) and "results" in item:
            entries.extend(item.get("results") or [])
        elif isinstance(item, dict):
            entries.append(item)
    return entries


def _evidence_problems(task: dict) -> list[str]:
    evidence = task.get("evidence") or []
    if not evidence:
        return ["evidence citation nahi hai"]
    problems = []
    for item in evidence:
        try:
            problems.extend(Citation.from_dict(item).validate())
        except (TypeError, ValueError) as exc:
            problems.append(f"evidence citation galat: {exc}")
            continue
        if isinstance(item, dict) and item.get("exit_code") != 0:
            problems.append(
                f"evidence exit_code {item.get('exit_code')} hai, 0 nahi")
    return problems


def _fmt_seconds(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0))
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 5400:
        return f"{seconds / 60:.1f}m ({seconds:.0f}s)"
    return f"{seconds / 3600:.2f}h ({seconds:.0f}s)"


def _short(text, limit=80) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def build_report(state: dict, verify_results=None,
                 root: str | Path | None = None,
                 now: float | None = None) -> dict:
    """Structured detailed report. Model ka koi daava input nahi hai."""
    if not isinstance(state, dict):
        raise MissionReportError(
            f"report ke liye state dict chahiye, "
            f"{type(state).__name__} mila.")
    for key in ("goal_id", "goal", "status", "budget", "tasks"):
        if key not in state:
            raise MissionReportError(
                f"state me {key!r} missing hai — report invent "
                f"nahi hoga.")
    tasks = list(state.get("tasks") or [])
    budget = state.get("budget") or {}
    entries = _verify_entries(verify_results)

    # --- anti-fake-done: done ka faisla sach se, state/model daave se nahi
    fake_reasons = []
    if not tasks:
        fake_reasons.append("checklist khali hai")
    for task in tasks:
        if task.get("status") != "done":
            fake_reasons.append(
                f"task {task.get('id')} {task.get('status')} hai")
        else:
            for problem in _evidence_problems(task):
                fake_reasons.append(f"task {task.get('id')}: {problem}")
    for entry in entries:
        if entry.get("status") != "passed":
            fake_reasons.append(
                f"verify {entry.get('id')} {entry.get('status')} hai "
                f"(exit {entry.get('exit_code')})")
            continue
        ev = entry.get("evidence") or {}
        if not ev.get("command") or ev.get("exit_code") != 0 \
                or not ev.get("path"):
            fake_reasons.append(
                f"verify {entry.get('id')} passed par evidence "
                f"(command+exit_code+path) adhura hai")
        elif not Path(str(ev["path"])).is_file():
            fake_reasons.append(
                f"verify {entry.get('id')} ka evidence log missing "
                f"hai: {ev['path']}")
    verified_done = not fake_reasons
    claimed_done = str(state.get("status") or "").lower() == "done"

    blocked_tasks = [t for t in tasks if t.get("status") == "blocked"]
    blocked_question = str(
        state.get("blocked_on_user") or state.get("question") or "")
    failed_tasks = [t for t in tasks if t.get("status") == "failed"]
    open_tasks = [t for t in tasks
                  if t.get("status") in ("pending", "running")]
    if verified_done:
        status = "done"
    elif blocked_tasks or blocked_question:
        status = "blocked"
    elif failed_tasks and not open_tasks:
        status = "failed"
    elif str(state.get("status") or "") in ("failed", "stopped",
                                            "paused"):
        status = str(state["status"])
    else:
        status = "in_progress"

    # --- pending / blocked exact (deps wait ke saath)
    done_ids = {t["id"] for t in tasks if t.get("status") == "done"}
    pending_exact = []
    for task in tasks:
        if task.get("status") in ("pending", "running"):
            waiting = [d for d in task.get("depends_on") or []
                       if d not in done_ids]
            pending_exact.append({
                "id": task.get("id"), "desc": task.get("desc", ""),
                "status": task.get("status"), "waiting_on": waiting})
    blocked_exact = [{
        "id": t.get("id"), "desc": t.get("desc", ""),
        "reason": str(t.get("blocked_reason") or t.get("question")
                      or t.get("reason")
                      or "wajah state me nahi likhi"),
    } for t in blocked_tasks]
    if blocked_question:
        blocked_exact.append({"id": "goal", "desc": state["goal"],
                              "reason": blocked_question})

    # --- artifacts: union, root mile to existence system check kare
    artifacts, seen = [], set()
    for task in tasks:
        for path in task.get("artifacts") or []:
            if str(path) not in seen:
                seen.add(str(path))
                exists = None
                if root is not None:
                    candidate = Path(str(path))
                    if not candidate.is_absolute():
                        candidate = Path(root) / candidate
                    exists = candidate.exists()
                artifacts.append({"path": str(path), "exists": exists,
                                  "task_id": task.get("id")})

    # --- time: budget sach + wall clock, jo bada ho
    now = time.time() if now is None else now
    started = budget.get("started_at") or state.get("created_at")
    wall = (now - started) if isinstance(started, (int, float)) else 0
    time_used = max(float(budget.get("time_used_s") or 0), wall, 0)

    ready = ready_tasks(state) if tasks else []
    if verified_done:
        next_step = "koi nahi — goal verified done hai"
    elif blocked_exact:
        next_step = f"user jawab chahiye: {blocked_exact[0]['reason']}"
    elif ready:
        next_step = f"{ready[0]['id']}: {_short(ready[0].get('desc', ''))}"
    elif pending_exact:
        next_step = (f"{pending_exact[0]['id']} (deps ka wait: "
                     f"{', '.join(pending_exact[0]['waiting_on'])})")
    elif failed_tasks:
        next_step = f"failed task {failed_tasks[0]['id']} ka faisla karo"
    else:
        next_step = "koi nahi"

    return {
        "goal_id": state["goal_id"],
        "goal": state["goal"],
        "status": status,
        "claimed_done": claimed_done,
        "verified_done": verified_done,
        "fake_done_reasons": fake_reasons if claimed_done
        and not verified_done else [],
        "not_done_reasons": fake_reasons,
        "checklist": [{
            "id": t.get("id"), "desc": t.get("desc", ""),
            "status": t.get("status"), "attempts": t.get("attempts", 0),
            "depends_on": list(t.get("depends_on") or []),
            "acceptance": t.get("acceptance", ""),
            "evidence": list(t.get("evidence") or []),
            "artifacts": list(t.get("artifacts") or []),
        } for t in tasks],
        "checklist_summary": (
            f"{len(done_ids)}/{len(tasks)} done, "
            f"{len(tasks) - len(done_ids)} pending"
            + (f" ({', '.join(t['id'] for t in tasks if t.get('status') != 'done')})"
               if len(done_ids) < len(tasks) else "")),
        "verify": entries,
        "verify_log": list(state.get("verify_log") or []),
        "rounds_used": int(budget.get("rounds_used") or 0),
        "rounds_max": int(budget.get("rounds_max") or 60),
        "time_used_s": time_used,
        "time_budget_s": float(budget.get("time_budget_s") or 0),
        "no_progress_strikes": int(
            budget.get("no_progress_strikes") or 0),
        "failures": list(state.get("failures") or []),
        "failed_tasks": [t.get("id") for t in failed_tasks],
        "artifacts": artifacts,
        "pending": pending_exact,
        "blocked": blocked_exact,
        "next": next_step,
        "resume_command": f"dot resume {state['goal_id']}",
        "baseline": state.get("baseline") or baseline_tag_plan(
            state, root=root),
    }


def _short(text, limit=80) -> str:
    """Report chhoti: lambi desc ek line me kat kar. Poori desc
    har task ke saath teen baar chipkana dump tha, report nahi."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _cmd_text(command) -> str:
    if isinstance(command, (list, tuple)):
        return " ".join(str(c) for c in command)
    return str(command or "")


def render_report(report: dict) -> str:
    """Detailed report block — system render, model text nahi."""
    lines = [(f"GOAL: {report['goal']} ({report['goal_id']}) "
              f"| STATUS: {report['status']}")]
    if report["fake_done_reasons"]:
        lines.append("⚠️ FAKE-DONE BLOCKED — state/model ne done bola, "
                     "sach ye hai: "
                     + "; ".join(report["fake_done_reasons"]))
    lines.append(f"CHECKLIST: {report['checklist_summary']}")
    for task in report["checklist"]:
        deps = (f" (deps: {', '.join(task['depends_on'])})"
                if task["depends_on"] else "")
        lines.append(
            f"{MARKS.get(task['status'], '?')} {task['id']}: "
            f"{_short(task['desc'])} [{task['status']}, "
            f"attempts {task['attempts']}]{deps}")
        for ev in task["evidence"]:
            if isinstance(ev, dict):
                lines.append(
                    f"    evidence: {ev.get('kind', '?')} "
                    f"{ev.get('path', '')} | cmd: "
                    f"{_cmd_text(ev.get('command'))} | "
                    f"exit {ev.get('exit_code')}")
    if report["verify"]:
        lines.append("VERIFY:")
        for entry in report["verify"]:
            ev = entry.get("evidence") or {}
            lines.append(
                f"- {entry.get('id')} [{entry.get('kind', '?')}]: "
                f"{entry.get('status')} exit {entry.get('exit_code')} "
                f"| cmd: {_cmd_text(ev.get('command'))} "
                f"| evidence: {ev.get('path', 'missing')}")
            stderr = str(entry.get("stderr") or "").strip()
            if stderr:
                lines.append(f"    stderr: {stderr[:300]}")
    else:
        lines.append("VERIFY: koi verify result nahi diya gaya — "
                     "task evidence upar hai, goal-level verify "
                     "bina done claim nahi banega.")
    if report["failures"]:
        lines.append("FAILURES:")
        for failure in report["failures"]:
            lines.append(f"- {failure.get('task_id')}: "
                         f"{failure.get('reason')}")
    else:
        lines.append("FAILURES: koi nahi")
    if report["artifacts"]:
        lines.append("ARTIFACTS:")
        for artifact in report["artifacts"]:
            mark = ("✅ exists" if artifact["exists"] is True else
                    "❌ missing" if artifact["exists"] is False else
                    "existence check nahi hua")
            lines.append(f"- {artifact['path']} [{mark}, "
                         f"task {artifact['task_id']}]")
    else:
        lines.append("ARTIFACTS: koi nahi")
    if report["pending"]:
        lines.append("PENDING (exact):")
        for item in report["pending"]:
            wait = (f" — deps wait: {', '.join(item['waiting_on'])}"
                    if item["waiting_on"] else "")
            lines.append(f"- {item['id']}: {_short(item['desc'])} "
                         f"[{item['status']}]{wait}")
    else:
        lines.append("PENDING: koi nahi")
    if report["blocked"]:
        lines.append("BLOCKED (exact):")
        for item in report["blocked"]:
            lines.append(f"- {item['id']}: {_short(item['desc'])} — "
                         f"{_short(item['reason'], 200)}")
    baseline = report["baseline"]
    lines.append(
        f"BASELINE: tag {baseline['tag']} "
        f"[executed: {baseline.get('executed', False)}, "
        f"pushed: {baseline.get('pushed', False)}; push hard gate hai]")
    lines.append(
        f"TIME: used {_fmt_seconds(report['time_used_s'])} / "
        f"budget {_fmt_seconds(report['time_budget_s'])} | "
        f"no-progress strikes: {report['no_progress_strikes']}")
    lines.append(f"ROUNDS {report['rounds_used']}/"
                 f"{report['rounds_max']} | NEXT: {report['next']}")
    if report["status"] != "done":
        lines.append(f"RESUME: {report['resume_command']}")
    return "\n".join(lines)


def detailed_report(state: dict, verify_results=None,
                    root: str | Path | None = None,
                    now: float | None = None) -> str:
    return render_report(build_report(state, verify_results, root, now))


# ---------------------------------------------------------------------------
# Hooks — chat path me 1-2 line each, kabhi raise nahi
# ---------------------------------------------------------------------------

def final_report_hook(root: str | Path, verify_results=None) -> str:
    """Goal end par: state.json se detailed report, model se nahi."""
    try:
        state = StateStore(root).load()
    except MissionStateError as exc:
        return f"Detailed report nahi bana — state sach: {exc}"
    if state is None:
        return ("Detailed report nahi bana — koi mission state nahi "
                "hai (.dot/state.json missing).")
    try:
        return detailed_report(state, verify_results, root=root)
    except MissionReportError as exc:
        return f"Detailed report nahi bana — {exc}"


def resume_hook(message: str, root: str | Path) -> str | None:
    """'dot resume <id>' -> resume + detailed report; warna None."""
    parts = (message or "").strip().split()
    if len(parts) != 3 or parts[0].lower() != "dot" \
            or parts[1].lower() != "resume":
        return None
    store = StateStore(root)
    try:
        state = store.load()
    except MissionStateError as exc:
        return f"Resume nahi hua — state sach: {exc}"
    if state is None:
        return ("Resume nahi hua — koi mission state nahi hai "
                "(.dot/state.json missing).")
    if parts[2] != state["goal_id"]:
        return (f"Resume nahi hua — id {parts[2]!r} state ke goal "
                f"{state['goal_id']!r} se match nahi karta. "
                f"Sahi command: dot resume {state['goal_id']}")
    resumed = resume(store)
    return detailed_report(resumed, root=root)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2 or args[0] not in ("report", "baseline-plan",
                                        "resume"):
        print("usage: python -m ora_dot.mission_report "
              "report|baseline-plan <root> | resume <root> <goal_id>",
              file=sys.stderr)
        return 2
    command, root = args[0], args[1]
    if command == "report":
        print(final_report_hook(root))
        return 0
    if command == "resume":
        if len(args) != 3:
            print("usage: resume <root> <goal_id>", file=sys.stderr)
            return 2
        print(resume_hook(f"dot resume {args[2]}", root))
        return 0
    try:
        state = StateStore(root).load()
    except MissionStateError as exc:
        print(f"Baseline plan nahi bana: {exc}", file=sys.stderr)
        return 1
    if state is None:
        print("Baseline plan nahi bana — state missing hai.",
              file=sys.stderr)
        return 1
    plan = baseline_tag_plan(state, root=root)
    print(f"tag: {plan['tag']}")
    print(f"local (reversible, hard gate nahi): "
          f"{' '.join(plan['local_argv'])}")
    print(f"push (HARD GATE, card bina kabhi nahi): "
          f"{' '.join(plan['push_argv'])}")
    print(plan["rollback_note"])
    print("executed: False, pushed: False")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
