"""Mission Phase 4 — budget + self-continue.

Purana sach: chat loop ``max_tool_rounds=5`` par ruk jata tha aur user ko
"continue" kehna padta tha. Ab budget goal-scoped hai:

- rounds_max default 60 (config: ``mission_rounds_max`` /
  ORA_DOT_MISSION_ROUNDS_MAX), time budget bhi (config:
  ``mission_time_budget_seconds`` / ORA_DOT_MISSION_TIME_BUDGET_SECONDS,
  Qwen slow hai isliye ghanta-bhar ka default).
- ``.dot/state.json`` (Phase 0/1 schema: tasks / budget / evidence) me
  goal apna budget de sakta hai — wahi jeet-ta hai, config fallback hai.
- Loop ke stop sach, model ke daave par nahi, state par:
  state done -> stop (verified jab evidence hai);
  budget khatam -> stop + resume point state me + clean report;
  blocked_on_user -> stop + exact question;
  progress 0 teen baar -> stop + escalation (loop nahi).
- Progress = state.json ka koi asal field badla (tasks/evidence/status).
  Tokens, lambi baatein, ya hamare apne budget counters progress NAHI.
- Har continue ek fresh prompt hai: current state + next pending task
  + last result. Rounds khatam hon to user ke "continue" ka intezaar
  nahi — loop khud naya turn chalata hai, budget ke andar.

Ye module alag file hai taaki Phase 0/1 state modules se takrao kam ho:
state sirf padhta hai, aur sirf ``resume`` + budget counters likhta hai
(atomic), tasks/evidence ko haath nahi lagata. Hard gates, kill-switch
aur Sentinel switch is file ke bahar hain — yahan kuch ON/OFF nahi hota.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_ROUNDS_MAX = 60
DEFAULT_TIME_MAX_SECONDS = 3600.0
NO_PROGRESS_LIMIT = 3

_DONE = {"done", "completed", "complete", "verified", "finished"}
_ACTIVE = {"running", "in_progress", "in-progress", "pending", "active",
           "started", ""}
# Hamare apne likhe fields progress nahi gine jaate.
_VOLATILE = {"budget", "resume", "mission_report", "updated_at",
             "last_run_at"}


@dataclass
class Budget:
    rounds_max: int = DEFAULT_ROUNDS_MAX
    time_max_seconds: float = DEFAULT_TIME_MAX_SECONDS


def state_path_for(settings) -> Path:
    """Mission state file: config override, warna <workdir>/.dot/state.json."""
    override = str(getattr(settings, "mission_state_path", "") or "").strip()
    if override:
        return Path(override).expanduser()
    workdir = getattr(settings, "workdir", None) or Path.home()
    return Path(workdir) / ".dot" / "state.json"


def read_state(path) -> dict | None:
    """State dict, ya None (file nahi / kharab JSON / dict nahi).
    Kharab state par chat kabhi crash nahi hota."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    try:
        state = json.loads(raw)
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    return None


def budget_from(state: dict | None, settings=None) -> Budget:
    """Goal-scoped budget: state.json budget pehle, config fallback.

    State keys (Phase 0/1 schema ke tolerant naam): rounds_max /
    max_rounds / rounds; time_max_seconds / max_seconds /
    time_budget_seconds, ya minutes wale naam (x60)."""
    rounds = _num(getattr(settings, "mission_rounds_max", None)) \
        or DEFAULT_ROUNDS_MAX
    seconds = _num(getattr(settings, "mission_time_budget_seconds", None)) \
        or DEFAULT_TIME_MAX_SECONDS
    b = (state or {}).get("budget")
    if isinstance(b, dict):
        for key in ("rounds_max", "max_rounds", "rounds"):
            if _num(b.get(key)):
                rounds = _num(b[key])
                break
        for key in ("time_max_seconds", "max_seconds",
                    "time_budget_seconds"):
            if _num(b.get(key)):
                seconds = _num(b[key])
                break
        else:
            for key in ("time_max_minutes", "max_minutes",
                        "time_budget_minutes"):
                if _num(b.get(key)):
                    seconds = _num(b[key]) * 60
                    break
    return Budget(rounds_max=max(1, int(rounds)),
                  time_max_seconds=max(1.0, float(seconds)))


def tasks_of(state: dict | None) -> list[dict]:
    tasks = (state or {}).get("tasks")
    if isinstance(tasks, dict):
        out = []
        for tid, t in tasks.items():
            if isinstance(t, dict):
                out.append({"id": tid, **t})
            else:
                out.append({"id": tid, "title": str(t)})
        return out
    if isinstance(tasks, list):
        return [t if isinstance(t, dict) else {"title": str(t)}
                for t in tasks]
    return []


def _task_done(task: dict) -> bool:
    if task.get("done") is True:
        return True
    return str(task.get("status") or "").strip().lower() in _DONE


def next_pending_task(state: dict | None) -> dict | None:
    for task in tasks_of(state):
        if not _task_done(task):
            return task
    return None


def is_done(state: dict | None) -> bool:
    if not state:
        return False
    if str(state.get("status") or "").strip().lower() in _DONE:
        return True
    tasks = tasks_of(state)
    return bool(tasks) and all(_task_done(t) for t in tasks)


def is_verified(state: dict | None) -> bool:
    """Done tab verified jab evidence asal me state me hai."""
    if not is_done(state):
        return False
    evidence = (state or {}).get("evidence")
    if isinstance(evidence, (list, dict, str)):
        return bool(evidence)
    tasks = tasks_of(state)
    return bool(tasks) and all(
        t.get("evidence") or t.get("proof") for t in tasks)


def blocked_question(state: dict | None) -> str | None:
    if not state:
        return None
    blocked = state.get("blocked_on_user")
    if isinstance(blocked, dict):
        q = blocked.get("question") or blocked.get("ask")
        if q:
            return str(q)
    if isinstance(blocked, str) and blocked.strip():
        return blocked.strip()
    if str(state.get("status") or "").strip().lower() == "blocked_on_user":
        q = state.get("question") or state.get("blocked_question")
        return str(q) if q else "User ka jawab chahiye — sawal state me nahi likha."
    return None


def is_active(state: dict | None) -> bool:
    """Mission chal raha hai? Done/blocked par self-continue nahi."""
    if not state or is_done(state) or blocked_question(state):
        return False
    status = str(state.get("status") or "").strip().lower()
    if status in _ACTIVE:
        return bool(tasks_of(state)) or status not in ("", "pending")
    return next_pending_task(state) is not None


def fingerprint(state: dict | None) -> str:
    """Progress ka saboot: asal fields ka hash. Budget counters aur
    resume hamare apne likhe hain — wo badalna progress nahi."""
    if not state:
        return ""
    core = {k: v for k, v in state.items() if k not in _VOLATILE}
    blob = json.dumps(core, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def fresh_prompt(state: dict | None, *, original_message: str,
                 last_result: str | None, round_no: int,
                 budget: Budget, rounds_used: int) -> str:
    """Har continue ka fresh prompt: current state + next pending task
    + last result. Purani chat history par bharosa nahi."""
    nxt = next_pending_task(state)
    state_view = {
        k: state.get(k) for k in ("status", "goal", "tasks", "evidence")
        if state and state.get(k) is not None
    }
    lines = [
        "[Mission self-continue — naya turn, user ka intezaar mat karo]",
        # Offline-resume note poora chipkana har round prompt
        # phulata tha; asal kaam ka sirf shuru ka hissa kaafi hai,
        # checklist state me hai hi.
        f"Asal kaam: {str(original_message)[:500]}",
        (f"Budget: round {rounds_used + 1}/{budget.rounds_max}, "
         f"time budget {int(budget.time_max_seconds)}s."),
        "Current state (.dot/state.json):",
        json.dumps(state_view, default=str)[:4000],
    ]
    if nxt is not None:
        lines.append("Next pending task: "
                     + json.dumps(nxt, default=str)[:500])
    if last_result:
        lines.append("Last result: " + str(last_result)[:1000])
    lines.append(
        "Sirf next pending task par kaam karo. Kaam ke baad "
        ".dot/state.json update karo (task status + evidence) — "
        "progress wahi se gina jayega, baaton se nahi. Sab tasks done "
        "hon to status done + evidence likho. User se kuch chahiye to "
        "status blocked_on_user aur blocked_on_user.question me exact "
        "sawal likho. 'Continue' mat mango — budget ke andar agla turn "
        "khud chalega.")
    return "\n".join(lines)


def write_resume(path, report: dict) -> bool:
    """Resume point + budget counters state me, atomic. Tasks/evidence
    as-is rehte hain. File na ho to nayi state invent nahi hoti."""
    state = read_state(path)
    if state is None:
        return False
    budget = state.get("budget")
    if not isinstance(budget, dict):
        budget = {}
        state["budget"] = budget
    budget["rounds_used"] = report.get("rounds_used", 0)
    budget["elapsed_seconds"] = round(report.get("elapsed_seconds", 0), 1)
    state["resume"] = {
        "reason": report.get("status"),
        "next_task": (report.get("resume_point") or {}).get("next_task"),
        "rounds_used": report.get("rounds_used", 0),
        "question": report.get("question"),
    }
    state["mission_report"] = {
        "status": report.get("status"),
        "verified": report.get("verified", False),
        "rounds_used": report.get("rounds_used", 0),
    }
    target = Path(path)
    tmp = target.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(state, indent=2, default=str),
                       encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        return False
    return True


def _failure_sig(result: dict) -> str | None:
    if not isinstance(result, dict):
        return None
    if result.get("status") == "failed" or result.get("error"):
        return str(result.get("error") or result.get("reply")
                   or "failed")[:300]
    for action in reversed(result.get("actions") or []):
        res = action.get("result") if isinstance(action, dict) else None
        if isinstance(res, dict) and res.get("ok") is False \
                and res.get("error"):
            return str(res["error"])[:300]
    return None


def _report(status, *, state, rounds_used, elapsed, budget,
            last_reply="", question=None, budget_reason=None,
            failure=None) -> dict:
    nxt = next_pending_task(state)
    done_n = sum(1 for t in tasks_of(state) if _task_done(t))
    total_n = len(tasks_of(state))
    if status == "done":
        reply = (f"Mission done — state verified"
                 f"{'' if is_verified(state) else ' (evidence state me nahi)'}"
                 f": {done_n}/{total_n} tasks, {rounds_used} rounds.")
    elif status == "budget_exhausted":
        why = "time" if budget_reason == "time" else "rounds"
        reply = (f"Mission budget khatam ({why}): {rounds_used}/"
                 f"{budget.rounds_max} rounds, {int(elapsed)}s/"
                 f"{int(budget.time_max_seconds)}s. "
                 f"{done_n}/{total_n} tasks done. Resume point state me "
                 f"save hai"
                 + (f" — agla task: {nxt.get('title') or nxt.get('id')}."
                    if nxt else "."))
    elif status == "blocked_on_user":
        reply = f"Mission ruka — user ka jawab chahiye: {question}"
    elif status == "escalated_no_progress":
        reply = (f"Mission escalate: {NO_PROGRESS_LIMIT} baar progress 0 "
                 f"(state.json nahi badla), isliye loop roka. "
                 f"{done_n}/{total_n} tasks done, {rounds_used} rounds."
                 + (f" Last failure: {failure}" if failure else ""))
    elif status == "cancelled":
        reply = last_reply or "Mission user ne roka."
    else:
        reply = last_reply
    return {
        "status": status,
        "reply": reply,
        "verified": is_verified(state),
        "rounds_used": rounds_used,
        "rounds_max": budget.rounds_max,
        "elapsed_seconds": elapsed,
        "time_max_seconds": budget.time_max_seconds,
        "budget_reason": budget_reason,
        "question": question,
        "failure": failure,
        "tasks_done": done_n,
        "tasks_total": total_n,
        "resume_point": {"next_task": nxt,
                         "rounds_used": rounds_used},
        "last_reply": last_reply,
    }


async def run_self_continue(turn_fn, *, state_path, original_message: str,
                            settings=None, clock=time.monotonic) -> dict:
    """Budget ke andar khud naya turn chalao jab tak state done /
    blocked / budget khatam / progress 0 x3 na ho.

    ``turn_fn(prompt, info)`` ek fresh chat turn hai (sync ya async);
    info me rounds_left / seconds_left / round_no milta hai taaki chat
    path apna tool-round cap bhi budget se bandh sake. Result dict me
    ``rounds_used`` ho to wahi gina jata hai, warna 1 round per turn.
    """
    path = Path(state_path)
    state = read_state(path)
    budget = budget_from(state, settings)
    started = clock()
    rounds_used = 0
    no_progress = 0
    last_result: str | None = None
    last_reply = ""
    last_failure: str | None = None
    same_failure = 0

    def finish(status, **kw):
        report = _report(status, state=read_state(path) or state,
                         rounds_used=rounds_used,
                         elapsed=clock() - started, budget=budget,
                         last_reply=last_reply, **kw)
        write_resume(path, report)
        return report

    while True:
        state = read_state(path)
        if is_done(state):
            return finish("done")
        question = blocked_question(state)
        if question:
            return finish("blocked_on_user", question=question)
        elapsed = clock() - started
        if rounds_used >= budget.rounds_max:
            return finish("budget_exhausted", budget_reason="rounds")
        if elapsed >= budget.time_max_seconds:
            return finish("budget_exhausted", budget_reason="time")

        before = fingerprint(state)
        prompt = fresh_prompt(
            state, original_message=original_message,
            last_result=last_result, round_no=rounds_used + 1,
            budget=budget, rounds_used=rounds_used)
        info = {
            "round_no": rounds_used + 1,
            "rounds_left": budget.rounds_max - rounds_used,
            "seconds_left": max(0.0, budget.time_max_seconds - elapsed),
            "deadline": started + budget.time_max_seconds,
            "state_path": str(path),
        }
        result = turn_fn(prompt, info)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, dict):
            result = {"reply": str(result or ""), "status": "ok"}
        spent = result.get("rounds_used")
        if not isinstance(spent, (int, float)) or isinstance(spent, bool) \
                or spent < 1:
            spent = 1
        rounds_used += int(spent)
        last_reply = str(result.get("reply") or "")
        last_result = last_reply or str(result.get("error") or "")

        if result.get("status") == "cancelled":
            return finish("cancelled")
        approvals = result.get("pending_approvals") or []
        if approvals:
            first = approvals[0] if isinstance(approvals[0], dict) else {}
            q = (first.get("question") or first.get("title")
                 or first.get("summary")
                 or "Approval card par faisla chahiye.")
            return finish("blocked_on_user", question=str(q))

        after_state = read_state(path)
        if fingerprint(after_state) != before:
            no_progress = 0
        else:
            no_progress += 1
        failure = _failure_sig(result)
        if failure and failure == last_failure:
            same_failure += 1
        elif failure:
            same_failure = 1
        else:
            same_failure = 0
        last_failure = failure
        if no_progress >= NO_PROGRESS_LIMIT \
                or same_failure >= NO_PROGRESS_LIMIT:
            # Done/blocked ki jaanch pehle — aakhri turn ne kaam
            # khatam kiya ho to escalation galat hoga.
            if is_done(after_state):
                return finish("done")
            q = blocked_question(after_state)
            if q:
                return finish("blocked_on_user", question=q)
            return finish("escalated_no_progress", failure=failure)
