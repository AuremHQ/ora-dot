"""Mission Phase 1 — state store: .dot/state.json (2026-12-18).

Goal ek file me rehta hai, model ki yaad me nahi:

    {goal_id, goal, status,
     budget: {rounds_used, rounds_max=60, time_budget_s, time_used_s,
              started_at, no_progress_strikes, max_no_progress_strikes},
     tasks: [{id, desc, status, depends_on, acceptance, evidence,
              attempts, artifacts}],
     verify_log: [...], failures: [...]}

Crash-safe: har save ``state.json.tmp`` -> fsync -> ``os.replace``.
Har verified step par checkpoint. Kill ke baad resume: done tasks done
rehte hain, aadha chala (running) task pending ho jata hai, agla ready
task dependency order se milta hai.

Planner JSON malformed ho to clean error + 1 strict retry, phir stop —
kabhi aadha plan state me nahi ghusta. Task "done" tabhi jab evidence
me grounding citation (path + command + exit_code) ho.

``dot status`` isi file se render hota hai — model se nahi.
Stdlib only; hard gates / kill-switch / Sentinel untouched.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from .grounding import Citation

TASK_STATUSES = ("pending", "running", "done", "failed", "blocked")
GOAL_STATUSES = ("active", "paused", "done", "failed", "stopped")
DEFAULT_ROUNDS_MAX = 60
DEFAULT_TIME_BUDGET_S = 4 * 60 * 60  # 4 ghante
DEFAULT_MAX_NO_PROGRESS = 3


class MissionStateError(Exception):
    """Clean, user ko dikhane layak error (raw traceback nahi)."""


class PlannerParseError(MissionStateError):
    pass


def new_state(goal: str, rounds_max: int = DEFAULT_ROUNDS_MAX,
              time_budget_s: float = DEFAULT_TIME_BUDGET_S) -> dict:
    now = time.time()
    return {
        "goal_id": uuid.uuid4().hex[:12],
        "goal": goal,
        "status": "active",
        "budget": {
            "rounds_used": 0,
            "rounds_max": int(rounds_max),
            "time_budget_s": float(time_budget_s),
            "time_used_s": 0.0,
            "started_at": now,
            "no_progress_strikes": 0,
            "max_no_progress_strikes": DEFAULT_MAX_NO_PROGRESS,
        },
        "tasks": [],
        "verify_log": [],
        "failures": [],
        "created_at": now,
        "updated_at": now,
    }


def validate_state(state) -> list[str]:
    """Schema problems ki list; khali = sahi."""
    problems = []
    if not isinstance(state, dict):
        return ["state dict nahi hai"]
    for key in ("goal_id", "goal", "status", "budget", "tasks",
                "verify_log", "failures"):
        if key not in state:
            problems.append(f"missing key: {key}")
    if state.get("status") not in GOAL_STATUSES:
        problems.append(f"goal status galat: {state.get('status')!r}")
    budget = state.get("budget") or {}
    for key in ("rounds_used", "rounds_max", "time_budget_s",
                "time_used_s", "no_progress_strikes"):
        if not isinstance(budget.get(key), (int, float)):
            problems.append(f"budget.{key} number nahi hai")
    seen = set()
    for task in state.get("tasks") or []:
        for key in ("id", "desc", "status", "depends_on", "acceptance",
                    "evidence", "attempts", "artifacts"):
            if key not in task:
                problems.append(f"task {task.get('id')!r} missing {key}")
        if task.get("id") in seen:
            problems.append(f"duplicate task id: {task.get('id')!r}")
        seen.add(task.get("id"))
        if task.get("status") not in TASK_STATUSES:
            problems.append(f"task {task.get('id')!r} status galat: "
                            f"{task.get('status')!r}")
    for task in state.get("tasks") or []:
        for dep in task.get("depends_on") or []:
            if dep not in seen:
                problems.append(f"task {task.get('id')!r} ka dependency "
                                f"{dep!r} exist nahi karta")
    return problems


class StateStore:
    """``<root>/.dot/state.json`` ka crash-safe store."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.path = self.root / ".dot" / "state.json"

    def exists(self) -> bool:
        return self.path.is_file()

    def load(self) -> dict | None:
        """State padho; file nahi to None, corrupt ho to clean error."""
        if not self.path.is_file():
            return None
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MissionStateError(
                f"state.json padh nahi paya ({self.path}): "
                f"{type(exc).__name__}: {exc}. File as-is rakhi hai, "
                f"overwrite nahi ki.") from exc
        problems = validate_state(state)
        if problems:
            raise MissionStateError(
                "state.json schema galat hai: " + "; ".join(problems))
        return state

    def save(self, state: dict) -> dict:
        """Atomic save: .tmp likho, fsync, os.replace."""
        problems = validate_state(state)
        if problems:
            raise MissionStateError(
                "galat state save nahi hoga: " + "; ".join(problems))
        state["updated_at"] = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        return state

    def checkpoint(self, state: dict, event: str,
                   detail: str = "") -> dict:
        """Verified step ka checkpoint — verify_log + atomic save."""
        state["verify_log"].append(
            {"ts": time.time(), "event": event, "detail": detail})
        return self.save(state)

    def load_or_create(self, goal: str, **budget_kw) -> tuple[dict, bool]:
        """(state, resumed?) — purana state hai to wahi, naya nahi."""
        state = self.load()
        if state is not None:
            return state, True
        state = new_state(goal, **budget_kw)
        self.checkpoint(state, "goal_created", goal)
        return state, False


# ---------------------------------------------------------------------------
# Planner JSON
# ---------------------------------------------------------------------------

STRICT_PLANNER_PROMPT = (
    "Sirf valid JSON do, koi prose nahi, koi markdown fence nahi. "
    'Format: {"tasks": [{"id": "t1", "desc": "...", '
    '"depends_on": [], "acceptance": "..."}]}')


def parse_planner_json(text: str) -> list[dict]:
    """Planner output -> validated task list. Malformed = clean error."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[4:] if raw.lower().startswith("json") else raw
        raw = raw.strip()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PlannerParseError(
            f"planner JSON malformed hai: {exc}. "
            f"Output ki shuruaat: {raw[:120]!r}") from exc
    tasks_in = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(tasks_in, list) or not tasks_in:
        raise PlannerParseError(
            'planner JSON me "tasks" list khali/missing hai.')
    tasks, seen = [], set()
    for i, item in enumerate(tasks_in):
        if not isinstance(item, dict):
            raise PlannerParseError(f"task #{i + 1} dict nahi hai.")
        tid = str(item.get("id") or f"t{i + 1}")
        desc = str(item.get("desc") or "").strip()
        if not desc:
            raise PlannerParseError(f"task {tid!r} ka desc khali hai.")
        if tid in seen:
            raise PlannerParseError(f"duplicate task id: {tid!r}")
        seen.add(tid)
        deps = item.get("depends_on") or []
        if not isinstance(deps, list):
            raise PlannerParseError(
                f"task {tid!r} ka depends_on list nahi hai.")
        tasks.append({
            "id": tid, "desc": desc, "status": "pending",
            "depends_on": [str(d) for d in deps],
            "acceptance": str(item.get("acceptance") or ""),
            "evidence": [], "attempts": 0, "artifacts": [],
        })
    for task in tasks:
        for dep in task["depends_on"]:
            if dep not in seen:
                raise PlannerParseError(
                    f"task {task['id']!r} ka dependency {dep!r} "
                    f"plan me hai hi nahi.")
    _check_cycles(tasks)
    return tasks


def _check_cycles(tasks: list[dict]) -> None:
    by_id = {t["id"]: t for t in tasks}
    visiting, done = set(), set()

    def walk(tid: str, trail: list[str]) -> None:
        if tid in done:
            return
        if tid in visiting:
            raise PlannerParseError(
                "dependency cycle hai: " + " -> ".join(trail + [tid]))
        visiting.add(tid)
        for dep in by_id[tid]["depends_on"]:
            walk(dep, trail + [tid])
        visiting.discard(tid)
        done.add(tid)

    for task in tasks:
        walk(task["id"], [])


def plan_with_retry(call_planner, goal: str) -> list[dict]:
    """Planner call; malformed par 1 strict retry, phir STOP.

    ``call_planner(prompt) -> str``. Dusri baar bhi malformed ho to
    PlannerParseError — aadha plan kabhi state me nahi jata.
    """
    first = call_planner(goal)
    try:
        return parse_planner_json(first)
    except PlannerParseError:
        second = call_planner(
            f"{goal}\n\n{STRICT_PLANNER_PROMPT}\n"
            f"Pichla output malformed tha, dobara sirf JSON do.")
        return parse_planner_json(second)  # fail = stop, error upar


# ---------------------------------------------------------------------------
# Task chalana — dependency order, evidence, budget
# ---------------------------------------------------------------------------

def _task(state: dict, task_id: str) -> dict:
    for task in state["tasks"]:
        if task["id"] == task_id:
            return task
    raise MissionStateError(f"task {task_id!r} state me nahi hai.")


def ready_tasks(state: dict) -> list[dict]:
    """Pending tasks jinke saare dependencies done hain (plan order)."""
    done_ids = {t["id"] for t in state["tasks"] if t["status"] == "done"}
    return [t for t in state["tasks"]
            if t["status"] == "pending"
            and all(dep in done_ids for dep in t["depends_on"])]


def start_task(store: StateStore, state: dict, task_id: str) -> dict:
    """Dependency order enforce: deps done bina task start nahi hoga."""
    task = _task(state, task_id)
    if task["status"] != "pending":
        raise MissionStateError(
            f"task {task_id!r} {task['status']} hai, start nahi hoga.")
    done_ids = {t["id"] for t in state["tasks"] if t["status"] == "done"}
    waiting = [d for d in task["depends_on"] if d not in done_ids]
    if waiting:
        raise MissionStateError(
            f"task {task_id!r} rukha hai — pehle ye done karo: "
            + ", ".join(waiting))
    task["status"] = "running"
    task["attempts"] += 1
    store.checkpoint(state, "task_started", task_id)
    return task


def complete_task(store: StateStore, state: dict, task_id: str,
                  evidence: list[dict],
                  artifacts: list[str] | None = None) -> dict:
    """Done tabhi jab evidence me sahi citation ho (Phase 0 gate)."""
    task = _task(state, task_id)
    if not evidence:
        raise MissionStateError(
            f"task {task_id!r} done nahi hoga — evidence citation "
            f"(path + command + exit_code) chahiye.")
    for item in evidence:
        problems = Citation.from_dict(item).validate()
        if problems:
            raise MissionStateError(
                f"task {task_id!r} ka evidence citation galat hai: "
                + "; ".join(problems))
    task["evidence"] = list(evidence)
    task["artifacts"] = list(artifacts or task["artifacts"])
    task["status"] = "done"
    state["budget"]["no_progress_strikes"] = 0
    store.checkpoint(state, "task_done", task_id)
    return task


def fail_task(store: StateStore, state: dict, task_id: str,
              reason: str) -> dict:
    task = _task(state, task_id)
    task["status"] = "failed"
    state["failures"].append(
        {"ts": time.time(), "task_id": task_id, "reason": reason})
    store.checkpoint(state, "task_failed", f"{task_id}: {reason}")
    return task


def consume_round(store: StateStore, state: dict,
                  progressed: bool) -> str | None:
    """Ek round ginno. Budget khatam ho to wajah, warna None."""
    budget = state["budget"]
    budget["rounds_used"] += 1
    budget["time_used_s"] = max(
        budget["time_used_s"], time.time() - budget["started_at"])
    if progressed:
        budget["no_progress_strikes"] = 0
    else:
        budget["no_progress_strikes"] += 1
    store.save(state)
    if budget["rounds_used"] >= budget["rounds_max"]:
        return (f"rounds budget khatam: {budget['rounds_used']}/"
                f"{budget['rounds_max']}")
    if budget["time_used_s"] >= budget["time_budget_s"]:
        return (f"time budget khatam: {budget['time_used_s']:.0f}s/"
                f"{budget['time_budget_s']:.0f}s")
    if budget["no_progress_strikes"] >= budget["max_no_progress_strikes"]:
        return (f"progress nahi ho raha: "
                f"{budget['no_progress_strikes']} strikes")
    return None


def resume(store: StateStore) -> dict | None:
    """Kill ke baad resume: running -> pending, done as-is, checkpoint.

    State hi nahi hai to None (invented goal kabhi nahi).
    """
    state = store.load()
    if state is None:
        return None
    reset = [t["id"] for t in state["tasks"] if t["status"] == "running"]
    for task in state["tasks"]:
        if task["status"] == "running":
            task["status"] = "pending"
    store.checkpoint(state, "resumed",
                     "running reset: " + (", ".join(reset) or "koi nahi"))
    return state


def render_status(state: dict | None) -> str:
    """`dot status` — sirf state.json se, model se kabhi nahi."""
    if state is None:
        return ("Koi mission state nahi hai (.dot/state.json missing). "
                "Pehle goal shuru karo.")
    budget = state["budget"]
    tasks = state["tasks"]
    done = sum(1 for t in tasks if t["status"] == "done")
    lines = [
        f"Goal ({state['goal_id']}): {state['goal']}",
        f"Status: {state['status']} | tasks done: {done}/{len(tasks)}",
        (f"Budget: rounds {budget['rounds_used']}/{budget['rounds_max']}"
         f" | time {budget['time_used_s']:.0f}s/"
         f"{budget['time_budget_s']:.0f}s"
         f" | no-progress strikes: {budget['no_progress_strikes']}"),
    ]
    marks = {"done": "✅", "running": "🟡", "pending": "⚪",
             "failed": "❌", "blocked": "⛔"}
    for task in tasks:
        deps = (f" (deps: {', '.join(task['depends_on'])})"
                if task["depends_on"] else "")
        lines.append(f"{marks.get(task['status'], '?')} {task['id']}: "
                     f"{task['desc']} [{task['status']}, "
                     f"attempts {task['attempts']}]{deps}")
    ready = ready_tasks(state)
    if ready and state["status"] == "active":
        lines.append("Agla ready task: " + ", ".join(
            t["id"] for t in ready))
    if state["failures"]:
        last = state["failures"][-1]
        lines.append(f"Aakhri failure: {last['task_id']} — "
                     f"{last['reason']}")
    return "\n".join(lines)
