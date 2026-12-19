"""Mission integration wiring — Phase 0-6 ko asal chat path se jodo.

Main par jo hai wahi wire hota hai (2026-12-18 fresh check):
#389 core rules, #393 Phase 0+1 (grounding/state), #392 Phase 2+3
(verify/done-gate), #394 Phase 4 (budget/self-continue), #395 Phase 5+6 (repair ladder/project memory), #396 Phase 7+8
(mission_report detailed report) — sab merged (fresh check:
main 62b9c2b4). Final detailed report #396 ke final_report_hook
se banti hai, duplicate report system nahi banaya.

Chain (har link asal call hai, sirf import nahi):
  boot: mission_hooks.boot_hook (repo survey, per session ek baar)
        + StateStore load/resume + ProjectMemory.boot_resume
  plan: planner JSON (1 strict retry, phir stop) -> checklist state
        me, har task ke acceptance_specs + goal invariant specs
  har task: start_task (deps enforce) -> executor turn ->
        verify_acceptance (alag deterministic pass) ->
        evaluate_done (done-gate) -> complete_task citation evidence
        ke saath, ya verify fail par RepairLadder sach (switch OFF
        default = repair attempt nahi, blocked + exact question)
  end: detailed report SYSTEM banata hai state+verify_log se,
        model nahi; claim_guard.summarize_actions ko checklist
        pass hoti hai taaki adhoora kaam "Done" kabhi na bole
  resume: "dot resume [goal_id]" — running/blocked -> pending,
        done as-is, phir wahi self-continue loop

Purane faisle AS-IS: Sentinel switch yahan ON nahi hota (default
OFF sach report hota hai), kill-switch callable caller deta hai,
hard gates executor turn ke andar as-is (approval card aaye to
mission blocked_on_user rukta hai), colours untouched, downloads
nahi, Qwen4/model choice caller ki as-is, autonomy AUTO as-is.

Sach wali seema: mission tabhi shuru hota hai jab user saaf bole
("mission: ...", "goal: ...", "/mission ...") ya .dot/state.json
me active mission pehle se ho. Har aam chat par planner call nahi
chalti (Qwen slow hai, galat trigger ka risk) — auto-detect abhi
nahi hai, ye jaan-boojh kar bachi hui list me hai.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import claim_guard, mission_budget, mission_hooks
from .grounding import SessionGrounding
from .mission_done_gate import evaluate_done, summarize_checklist
from .mission_state import (
    STRICT_PLANNER_PROMPT,
    MissionStateError,
    PlannerParseError,
    StateStore,
    complete_task,
    new_state,
    parse_planner_json,
    ready_tasks,
    render_status,
    resume as state_resume,
    start_task,
)
from .mission_verify import REGISTRY, verify_acceptance
from .project_memory import ProjectMemory
from .repair_ladder import RepairLadder, sentinel_autofix_enabled

STATUS_COMMANDS = mission_hooks.STATUS_COMMANDS
_START_RE = re.compile(
    r"^\s*(?:/mission|mission|goal)\s*[:\-]\s*(.+)$",
    re.IGNORECASE | re.DOTALL)
_RESUME_RE = re.compile(
    r"^\s*(?:dot\s+resume|mission\s+resume|/mission\s+resume)"
    r"(?:\s+(\S+))?\s*$", re.IGNORECASE)

PLANNER_PROMPT = (
    "Tum mission planner ho. Goal ko chhote tasks me todo, dependency "
    "order ke saath. Sirf valid JSON do, koi prose nahi, koi markdown "
    "fence nahi. Format:\n"
    '{"tasks": [{"id": "t1", "desc": "...", "depends_on": [], '
    '"acceptance": "insaan ke liye ek line", '
    '"acceptance_specs": [{"id": "t1-file", "kind": "file", '
    '"path": "relative/path.txt"}]}], '
    '"goal_acceptance_specs": [{"id": "goal-config", "kind": "config", '
    '"path": "config.json"}]}\n'
    "Rules: har task par acceptance_specs LAZMI hai (khali = plan "
    "reject). kind sirf inme se: file, test_file, code_change, "
    "config, migration, ui_formatter. Command wale kind me command "
    "argv list ho (shell string kabhi nahi). goal_acceptance_specs "
    "wo invariant checks hain jo HAR task ke baad pass hone chahiye "
    "(jaise config parse), final file wala check nahi — final check "
    "system saare task specs dobara chala kar karta hai. Spec sirf "
    "data hai, checker tum nahi likhte.")

_CITATION_KIND = {
    "file": "filesystem", "config": "filesystem",
    "test_file": "test", "code_change": "build",
    "migration": "build", "ui_formatter": "build",
}


# ---------------------------------------------------------------------------
# Commands / root / checklist
# ---------------------------------------------------------------------------

def command_kind(message: str) -> tuple[str, str] | None:
    """('status'|'resume'|'start', arg) ya None (aam chat)."""
    text = (message or "").strip()
    if text.lower() in STATUS_COMMANDS:
        return ("status", "")
    m = _RESUME_RE.match(text)
    if m:
        return ("resume", m.group(1) or "")
    m = _START_RE.match(text)
    if m and m.group(1).strip():
        return ("start", m.group(1).strip())
    return None


def root_for(settings) -> Path:
    """Mission root: state file ke do level upar (<root>/.dot/state.json)."""
    return mission_budget.state_path_for(settings).parent.parent


def checklist(state: dict | None) -> list[dict]:
    """claim_guard.summarize_actions ko dene wali checklist."""
    return [{"id": t.get("id"), "title": t.get("desc") or t.get("title")
             or t.get("id"), "status": t.get("status")}
            for t in (state or {}).get("tasks") or []]


def checklist_for_settings(settings) -> list[dict] | None:
    """Chat path ke liye fail-soft checklist (state na ho to None,
    taaki aam chat ka summarize purana hi rahe)."""
    try:
        state = mission_budget.read_state(
            mission_budget.state_path_for(settings))
    except Exception:  # noqa: BLE001 - checklist kabhi chat na tode
        return None
    items = checklist(state)
    return items or None


def load_valid_state(root: str | Path) -> dict | None:
    """StateStore schema wala state, warna None. Corrupt state par
    MissionStateError — sach exact, overwrite kabhi nahi."""
    return StateStore(root).load()


def is_wireable(state: dict | None) -> bool:
    """Wire loop tabhi jab har pending task par acceptance_specs hon.
    Purana loose state (Phase 4 wala) purane raaste par rehta hai."""
    if not state or not state.get("tasks"):
        return False
    return all(isinstance(t.get("acceptance_specs"), list)
               and t["acceptance_specs"]
               for t in state["tasks"] if t.get("status") != "done")


# ---------------------------------------------------------------------------
# Boot: repo survey + state load + project resume
# ---------------------------------------------------------------------------

def boot(root: str | Path, session_id: str) -> dict:
    """Mission boot. Survey per session ek baar (mission_hooks),
    state load (corrupt = exact error), project memory resume.
    Kabhi raise nahi — error dict me sach aata hai."""
    root = Path(root)
    grounding = SessionGrounding(session_id)
    out: dict = {"root": str(root), "grounding": grounding,
                 "survey": None, "state": None, "project": None,
                 "error": None}
    try:
        out["survey"] = mission_hooks.boot_hook(root, grounding)
    except Exception as exc:  # noqa: BLE001
        out["survey"] = (f"Repo survey fail hua. Exact error: "
                         f"{type(exc).__name__}: {exc}")
    try:
        out["state"] = StateStore(root).load()
    except MissionStateError as exc:
        out["error"] = str(exc)
        return out
    try:
        out["project"] = ProjectMemory(root).boot_resume()
    except Exception as exc:  # noqa: BLE001
        out["project"] = {"summary": f"Project memory load fail: "
                                     f"{type(exc).__name__}: {exc}"}
    return out


def status_reply(root: str | Path) -> str:
    """'dot status' — state.json se, model se nahi."""
    return mission_hooks.status_hook("dot status", root) or \
        render_status(None)


def resume_state(root: str | Path, goal_id: str = "") -> dict:
    """Resume: running/blocked -> pending, done as-is, blocked
    question saaf. Galat goal_id = clean error, kuch nahi badla."""
    store = StateStore(root)
    state = store.load()
    if state is None:
        raise MissionStateError(
            "Resume karne ko koi mission state nahi hai "
            "(.dot/state.json missing).")
    if goal_id and goal_id != state.get("goal_id"):
        raise MissionStateError(
            f"goal_id {goal_id!r} state wale "
            f"{state.get('goal_id')!r} se match nahi karta — "
            f"resume nahi kiya.")
    state = state_resume(store)  # running -> pending + checkpoint
    reset = [t["id"] for t in state["tasks"]
             if t["status"] == "blocked"]
    for task in state["tasks"]:
        if task["status"] == "blocked":
            task["status"] = "pending"
    state.pop("blocked_on_user", None)
    if state.get("status") in ("paused", "stopped", "failed"):
        state["status"] = "active"
    store.checkpoint(state, "resumed_wire",
                     "blocked reset: " + (", ".join(reset) or "koi nahi"))
    return state


# ---------------------------------------------------------------------------
# Planner checklist
# ---------------------------------------------------------------------------

def _validate_specs(specs, where: str) -> list[dict]:
    if not isinstance(specs, list) or not specs:
        raise PlannerParseError(
            f"{where} par acceptance_specs khali/missing hai — "
            f"bina verify spec task done kabhi prove nahi hoga.")
    out = []
    for spec in specs:
        if not isinstance(spec, dict):
            raise PlannerParseError(f"{where} ka spec dict nahi hai.")
        kind = str(spec.get("kind") or "")
        if kind not in REGISTRY:
            raise PlannerParseError(
                f"{where} ka verify kind galat hai: {kind!r} "
                f"(registered: {', '.join(sorted(REGISTRY))})")
        for key in ("build", "lint", "tests", "forward", "rollback",
                    "formatter", "diff"):
            if key in spec and spec[key] is not None and not (
                    isinstance(spec[key], list) and spec[key]
                    and all(isinstance(c, str) and c
                            for c in spec[key])):
                raise PlannerParseError(
                    f"{where}.{key} argv list hona chahiye, "
                    f"shell string nahi.")
        out.append(dict(spec))
    return out


def _attach_specs(tasks: list[dict], raw_text: str) -> tuple[list, list]:
    """parse_planner_json specs gira deta hai; asal JSON se wapas
    jodo + validate karo. Goal invariant specs bhi lazmi."""
    raw = (raw_text or "").strip().strip("`")
    if raw.lower().startswith("json"):
        raw = raw[4:].strip()
    data = json.loads(raw)
    items = data.get("tasks") if isinstance(data, dict) else data
    by_id = {str(i.get("id") or f"t{n + 1}"): i
             for n, i in enumerate(items or []) if isinstance(i, dict)}
    for task in tasks:
        src = by_id.get(task["id"]) or {}
        task["acceptance_specs"] = _validate_specs(
            src.get("acceptance_specs") or src.get("verify"),
            f"task {task['id']}")
    goal_specs = _validate_specs(
        (data.get("goal_acceptance_specs") if isinstance(data, dict)
         else None), "goal")
    return tasks, goal_specs


def _parse_plan(text: str) -> tuple[list, list]:
    return _attach_specs(parse_planner_json(text), text)


def _save_plan(root, goal, tasks, goal_specs, settings) -> dict:
    store = StateStore(root)
    existing = store.load()
    if existing and existing.get("status") == "active" and \
            any(t["status"] != "done" for t in existing["tasks"]):
        raise MissionStateError(
            f"Pehle wala mission ({existing['goal_id']}: "
            f"{existing['goal']}) abhi active hai — naya plan uspar "
            f"overwrite nahi hoga. 'dot resume' se wahi chalao ya "
            f"pehle use khatam karo.")
    rounds = int(getattr(settings, "mission_rounds_max", 60) or 60)
    seconds = float(getattr(settings, "mission_time_budget_seconds",
                            3600) or 3600)
    state = new_state(goal, rounds_max=rounds, time_budget_s=seconds)
    # mission_budget time_budget_seconds padhta hai, time_budget_s nahi.
    state["budget"]["time_budget_seconds"] = seconds
    state["tasks"] = tasks
    state["goal_acceptance_specs"] = goal_specs
    store.checkpoint(state, "plan_created",
                     f"{len(tasks)} tasks, goal specs "
                     f"{len(goal_specs)}")
    return state


def plan_checklist(root, goal, call_planner, settings=None) -> dict:
    """Planner -> checklist state. Malformed = 1 strict retry, phir
    stop (PlannerParseError upar, aadha plan state me kabhi nahi)."""
    prompt = f"{PLANNER_PROMPT}\n\nGoal: {goal}"
    first = call_planner(prompt)
    try:
        tasks, goal_specs = _parse_plan(first)
    except (PlannerParseError, ValueError):
        second = call_planner(
            f"{prompt}\n\n{STRICT_PLANNER_PROMPT}\n"
            f"Pichla output malformed tha ya acceptance_specs/"
            f"goal_acceptance_specs missing the — dobara sirf JSON "
            f"do, har task par acceptance_specs ke saath.")
        tasks, goal_specs = _parse_plan(second)  # fail = stop
    return _save_plan(root, goal, tasks, goal_specs, settings)


async def plan_checklist_async(root, goal, call_planner, settings=None):
    """Async planner (chat adapter) — wahi retry sach."""
    prompt = f"{PLANNER_PROMPT}\n\nGoal: {goal}"
    first = await call_planner(prompt)
    try:
        tasks, goal_specs = _parse_plan(first)
    except (PlannerParseError, ValueError):
        second = await call_planner(
            f"{prompt}\n\n{STRICT_PLANNER_PROMPT}\n"
            f"Pichla output malformed tha ya acceptance_specs/"
            f"goal_acceptance_specs missing the — dobara sirf JSON "
            f"do, har task par acceptance_specs ke saath.")
        tasks, goal_specs = _parse_plan(second)
    return _save_plan(root, goal, tasks, goal_specs, settings)


# ---------------------------------------------------------------------------
# Har task: verify_acceptance + evaluate_done
# ---------------------------------------------------------------------------

def _citations(results, specs, session_id) -> list[dict]:
    out = []
    for result, spec in zip(results, specs):
        ev = result.get("evidence") or {}
        cmd = ev.get("command")
        out.append({
            "kind": _CITATION_KIND.get(result.get("kind"),
                                       "filesystem"),
            "path": str(spec.get("path") or ev.get("path") or ""),
            "command": " ".join(cmd) if isinstance(cmd, list)
                       else str(cmd or ""),
            "exit_code": int(ev.get("exit_code", -1)),
            "session_id": session_id,
            "ts": time.time(),
            "detail": f"verify log: {ev.get('path', '')}",
        })
    return out


def verify_task(root, task_id, session_id, *, ladder=None,
                settings=None, kill_switch=None) -> dict:
    """Ek task ka asal verify + done-gate. Executor ke daave par
    bharosa nahi — state me model ne done likha ho tab bhi verify
    fail = done nahi, task blocked + exact question.

    Returns {status: done|blocked, task_id, reason, question,
    acceptance, goal_verify, repair}."""
    root = Path(root)
    store = StateStore(root)
    state = store.load()
    task = next(t for t in state["tasks"] if t["id"] == task_id)
    specs = task.get("acceptance_specs") or []
    acceptance = verify_acceptance(specs, root)
    goal_specs = state.get("goal_acceptance_specs") or []
    goal_verify = verify_acceptance(goal_specs, root) \
        if goal_specs else None
    verdict = evaluate_done(acceptance, goal_verify)
    state["verify_log"].append({
        "ts": time.time(), "event": "verify_task",
        "detail": f"{task_id}: {verdict['status']} "
                  f"{verdict.get('reason', '')}"[:300]})
    if verdict["status"] == "done":
        citations = _citations(acceptance["results"], specs,
                               session_id)
        artifacts = [str(s["path"]) for s in specs if s.get("path")]
        # complete_task checkpoint khud karta hai; verify_log entry
        # usi save me jayegi kyunki state wahi object hai.
        complete_task(store, state, task_id, citations,
                      artifacts=artifacts)
        try:
            ProjectMemory(root).record_verified_step(
                task_id, task["desc"],
                evidence=f"{citations[0]['command']} exit 0 "
                         f"{citations[0]['path']}")
            # record_verified_step evidence me string jod deta hai;
            # citation dicts hi asal evidence rahen.
            fresh = store.load()
            ft = next(t for t in fresh["tasks"]
                      if t["id"] == task_id)
            ft["evidence"] = citations
            ft["status"] = "done"
            store.save(fresh)
        except Exception:  # noqa: BLE001 - memory fail, verify sach nahi badalta
            pass
        return {"status": "done", "task_id": task_id, "reason": "",
                "question": None, "acceptance": acceptance,
                "goal_verify": goal_verify, "repair": None}
    # Verify fail / goal gate band: done NAHI. Repair ladder sach —
    # switch OFF (default) to attempt hi nahi, blocked + question.
    reason = verdict.get("reason") or acceptance.get("reason") or \
        "verify pass nahi hua"
    ladder = ladder or RepairLadder(
        switch=lambda: sentinel_autofix_enabled(settings),
        kill_switch=kill_switch)
    repair = ladder.attempt(task_id, "verify_failed", reason)
    state = store.load()
    # Executor ne jhootha done likha ho to sach wapas: goal status
    # active, bina citation-evidence wala har "done" task pending.
    state["status"] = "active"
    for other in state["tasks"]:
        if other["status"] == "done" and not any(
                isinstance(e, dict) and e.get("exit_code") == 0
                for e in other.get("evidence") or []):
            other["status"] = "pending"
    task = next(t for t in state["tasks"] if t["id"] == task_id)
    task["status"] = "blocked"
    question = repair.get("question") or (
        f"Task {task_id} verify fail hua: {reason} — aage kya karu?")
    state["blocked_on_user"] = {"question": question,
                                "task_id": task_id,
                                "reason": reason}
    state["failures"].append({"ts": time.time(), "task_id": task_id,
                              "reason": reason,
                              "repair_status": repair.get("status")})
    store.checkpoint(state, "verify_failed_blocked",
                     f"{task_id}: {reason}"[:300])
    return {"status": "blocked", "task_id": task_id,
            "reason": reason, "question": question,
            "acceptance": acceptance, "goal_verify": goal_verify,
            "repair": repair}


# ---------------------------------------------------------------------------
# Final detailed report — system banata hai, model nahi
# ---------------------------------------------------------------------------

def final_report(root, report=None, actions=None,
                 verify_results=None) -> str:
    """Detailed report SYSTEM se: #396 mission_report.final_report_hook
    (state + verify results se, model se nahi) + claim_guard
    checklist line. mission_report na mile (purana main) to
    render_status fallback — invented report kabhi nahi."""
    root = Path(root)
    flat = []
    for verdict in verify_results or []:
        for key in ("acceptance", "goal_verify"):
            flat.extend((verdict.get(key) or {}).get("results")
                        or [])
    try:
        from . import mission_report
        text = mission_report.final_report_hook(root, flat or None)
    except Exception:  # noqa: BLE001 - purana main fallback
        try:
            text = render_status(StateStore(root).load())
        except MissionStateError as exc:
            return f"Mission report nahi ban payi — state sach: {exc}"
    lines = []
    try:
        state = StateStore(root).load()
    except MissionStateError:
        state = None
    if state:
        lines.append(summarize_checklist(checklist(state)))
        if actions is not None:
            lines.append(claim_guard.summarize_actions(
                actions, checklist=checklist(state)))
    if report:
        lines.append(f"Loop status: {report.get('status')} | "
                     f"verified: {report.get('verified')} | "
                     f"rounds {report.get('rounds_used')}/"
                     f"{report.get('rounds_max')}")
    return "\n".join(lines + [text])


# ---------------------------------------------------------------------------
# Poora mission loop (executor turn caller deta hai)
# ---------------------------------------------------------------------------

async def run_mission(turn_fn, *, root, settings=None,
                      session_id="mission", original_message="",
                      kill_switch=None) -> dict:
    """Boot -> har ready task executor turn + verify -> detailed
    report. Budget/self-continue mission_budget ka hai (user ko
    'continue' nahi kehna padta). turn_fn(prompt, info) -> result
    dict (sync ya async), asal chat path me ye _run_chat_async_core
    hai — hard gates usi ke andar as-is chalte hain."""
    root = Path(root)
    boot_info = boot(root, session_id)
    if boot_info["error"]:
        return {"status": "failed", "reply": boot_info["error"],
                "report": None, "boot": boot_info, "verify": []}
    state = boot_info["state"]
    if state is None or not state.get("tasks"):
        return {"status": "failed",
                "reply": "Mission state/checklist nahi hai — pehle "
                         "'mission: <goal>' se plan banao.",
                "report": None, "boot": boot_info, "verify": []}
    ladder = RepairLadder(
        switch=lambda: sentinel_autofix_enabled(settings),
        kill_switch=kill_switch)
    verify_results: list[dict] = []
    collected_actions: list[dict] = []
    last_reply = {"text": ""}

    async def _turn(prompt, info):
        store = StateStore(root)
        current = store.load()
        ready = ready_tasks(current)
        if not ready:
            return {"reply": "Koi ready task nahi (deps/blocked).",
                    "status": "ok", "rounds_used": 1}
        task = ready[0]
        start_task(store, current, task["id"])
        task_prompt = (
            f"[Mission task {task['id']}/{len(current['tasks'])} — "
            f"goal: {current['goal']}]\n"
            f"Checklist:\n" + "\n".join(
                f"- {t['id']}: {t['desc']} [{t['status']}]"
                for t in current["tasks"]) + "\n"
            f"Sirf ye task karo: {task['desc']}\n"
            f"Acceptance (system khud verify karega, tum daava mat "
            f"karo): {json.dumps(task.get('acceptance_specs'), default=str)}\n"
            f".dot/state.json ko haath mat lagao — task done system "
            f"verify ke baad hi mark karega. 'Continue' mat mango, "
            f"agla task khud chalega. Hard-gate kaam (delete/save/"
            f"credential/public/payment) par approval card hi "
            f"raasta hai, har mode me.")
        result = turn_fn(task_prompt, info)
        if hasattr(result, "__await__"):
            result = await result
        if not isinstance(result, dict):
            result = {"reply": str(result or ""), "status": "ok"}
        collected_actions.extend(result.get("actions") or [])
        gated, _blocked = mission_hooks.reply_gate_hook(
            str(result.get("reply") or ""), boot_info["grounding"])
        last_reply["text"] = gated
        if result.get("status") == "cancelled" or \
                result.get("pending_approvals"):
            # Approval card / cancel: verify nahi, task wapas pending,
            # mission_budget blocked/cancelled sach sambhalega.
            fresh = store.load()
            ft = next(t for t in fresh["tasks"]
                      if t["id"] == task["id"])
            if ft["status"] == "running":
                ft["status"] = "pending"
                store.save(fresh)
            return result
        verdict = verify_task(root, task["id"], session_id,
                              ladder=ladder, settings=settings,
                              kill_switch=kill_switch)
        verify_results.append(verdict)
        fresh = store.load()
        if all(t["status"] == "done" for t in fresh["tasks"]):
            fresh["status"] = "done"
            store.checkpoint(fresh, "goal_done",
                             "saare task verify pass")
        return {**result, "reply": gated,
                "mission_verify": verdict["status"]}

    report = await mission_budget.run_self_continue(
        _turn, state_path=root / ".dot" / "state.json",
        original_message=original_message or state["goal"],
        settings=settings)
    detailed = final_report(root, report,
                            actions=collected_actions,
                            verify_results=verify_results)
    reply = detailed
    if report["status"] == "done" and last_reply["text"]:
        reply = last_reply["text"].rstrip() + "\n\n" + detailed
    return {"status": report["status"], "reply": reply,
            "report": report, "detailed_report": detailed,
            "boot": {k: v for k, v in boot_info.items()
                     if k != "grounding"},
            "verify": verify_results,
            "actions": collected_actions}
