"""Phase A — the goal runner.

A goal is a small structured file (goal.json), not free text. The runner
walks its steps one at a time:

    checkpoint -> run ONE step -> PROOF (mechanical, fresh) ->
    pass: save state + audit + next
    fail: retries (network error: ONE rerun; logic error: 2 retries) ->
          declared alt -> ask the user -> no answer in 10 min = SAFE PAUSE

Walls, all in code:
* scope: a step whose target is outside ``scope`` is never run, it goes
  to ``later_list``;
* EXTERNAL steps (a side effect in the world) run once, are recorded in
  ``external_done`` and are SKIPPED on resume — no double send; a crash
  in the middle of one pauses instead of re-running;
* the budget (steps / minutes / questions) ends the goal as FAILED with
  the exact reason;
* "stop" ends it at once; one goal runs at a time;
* a step's own "ok" is never proof — only exit code, a fresh non-empty
  file, test output, an HTTP 200 or an expected string is.

Every tool a step uses still goes through the tool pipeline (scope, risk,
approval, run, capture, audit, history): the executor runs the normal
agent, so this module adds no way around it. State and audit rows are
secret-free.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import audit, guard

SCHEMA_VERSION = 1
ASK_TIMEOUT_S = 600            # 10 minutes with no answer = SAFE PAUSE
HEARTBEAT_S = 60               # a live goal reports in every minute
_ERR_CAP = 2000
LOGIC_RETRIES = 2
NETWORK_RERUNS = 1
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_PROOF_KINDS = ("exit_code", "file_exists", "test_passed", "url_200",
                "contains")
_TAIL = 500

_LOCK = threading.Lock()
_ACTIVE: str | None = None
_LIVE: dict[str, GoalRunner] = {}


class GoalError(Exception):
    """A goal could not be started / resumed. The message is plain."""


# ---- schema ------------------------------------------------------------------

def _positive(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def validate_goal(g) -> list[str]:
    """Every problem with a goal, plain words. Empty list = valid."""
    if not isinstance(g, dict):
        return ["goal must be an object"]
    errs: list[str] = []
    if g.get("schema_version") != SCHEMA_VERSION:
        errs.append(f"schema_version must be {SCHEMA_VERSION}")
    gid = g.get("goal_id")
    if not isinstance(gid, str) or not _ID_RE.match(gid):
        errs.append("goal_id must be 1-64 letters, digits, '_', '-', '.'")
    if not isinstance(g.get("goal"), str) or not g["goal"].strip():
        errs.append("goal must be a non-empty text")
    scope = g.get("scope")
    if (not isinstance(scope, list) or not scope
            or not all(isinstance(x, str) and x.strip() for x in scope)):
        errs.append("scope must be a non-empty list of paths / domains")
    if "later_list" in g and not isinstance(g["later_list"], list):
        errs.append("later_list must be a list")
    b = g.get("budget")
    if not isinstance(b, dict) or not (
            _positive(b.get("max_steps"))
            and _positive(b.get("max_minutes"))
            and (_positive(b.get("max_questions"))
                 or _positive(b.get("max_calls")))):
        errs.append("budget needs positive max_steps, max_minutes "
                    "and max_questions (or max_calls)")
    if isinstance(b, dict) and "max_calls" in b and not _positive(
            b.get("max_calls")):
        errs.append("budget max_calls must be positive")
    sc = g.get("stop_conditions")
    if sc is not None and not isinstance(sc, (dict, list)):
        errs.append("stop_conditions must be an object or list")
    steps = g.get("steps")
    if not isinstance(steps, list) or not steps:
        errs.append("steps must be a non-empty list")
        return errs
    seen: set[str] = set()
    external_seen = False
    for i, st in enumerate(steps):
        tag = f"step {i + 1}"
        if not isinstance(st, dict):
            errs.append(f"{tag}: must be an object")
            continue
        sid = st.get("id")
        if not isinstance(sid, str) or not _ID_RE.match(sid):
            errs.append(f"{tag}: bad id")
        elif sid in seen:
            errs.append(f"{tag}: duplicate id {sid}")
        else:
            seen.add(sid)
        if not isinstance(st.get("do"), str) or not st["do"].strip():
            errs.append(f"{tag}: do must be a non-empty text")
        t = st.get("type")
        if t not in ("LOCAL", "EXTERNAL"):
            errs.append(f"{tag}: type must be LOCAL or EXTERNAL")
        if t == "EXTERNAL":
            external_seen = True
        elif t == "LOCAL" and external_seen:
            errs.append(f"{tag}: a LOCAL step after an EXTERNAL one — "
                        "EXTERNAL steps go last in the plan")
        p = st.get("proof")
        if not isinstance(p, dict) or p.get("kind") not in _PROOF_KINDS:
            errs.append(f"{tag}: proof.kind must be one of "
                        + ", ".join(_PROOF_KINDS))
        else:
            need = {"file_exists": "path", "url_200": "url",
                    "contains": "value"}.get(p["kind"])
            if need and not isinstance(p.get(need), str):
                errs.append(f"{tag}: proof {p['kind']} needs {need}")
        if "alt" in st and not isinstance(st["alt"], str):
            errs.append(f"{tag}: alt must be text")
        if "target" in st and not isinstance(st["target"], str):
            errs.append(f"{tag}: target must be text")
    return errs


# ---- scope ----------------------------------------------------------------------

def _norm_path(p: str) -> str:
    p = p.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", p):
        p = p[0].lower() + p[1:]
    return p.rstrip("/") or "/"


def _is_domain(entry: str) -> bool:
    return ("/" not in entry and "\\" not in entry and "." in entry
            and not entry.startswith("."))


def in_scope(target: str | None, scope: list[str]) -> bool:
    """No target = nothing to check. A path must sit INSIDE a scope
    folder (real boundary: /work does not cover /workshop); a URL's host
    must be a scope domain or a subdomain of one (example.com does not
    cover example.com.evil.io)."""
    if not target:
        return True
    t = target.strip()
    parsed = urllib.parse.urlparse(t)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        host = parsed.hostname.lower()
        for s in scope:
            if _is_domain(s):
                d = s.lower()
                if host == d or host.endswith("." + d):
                    return True
        return False
    tp = _norm_path(t)
    if ".." in tp.split("/"):
        return False
    for s in scope:
        if _is_domain(s):
            continue
        sp = _norm_path(s)
        if tp == sp or tp.startswith(sp.rstrip("/") + "/"):
            return True
    return False


# ---- proof ----------------------------------------------------------------------

def _private_host(host: str) -> bool:
    h = host.strip("[]").lower()
    if h == "localhost" or h.endswith((".localhost", ".local", ".internal")):
        return True
    with contextlib.suppress(ValueError):
        ip = ipaddress.ip_address(h)
        return (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)
    try:
        infos = socket.getaddrinfo(h, None)
    except OSError:
        return False        # cannot resolve: the fetch itself will fail
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved):
            return True
    return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _default_http_get(url: str) -> int:
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "ora-dot"})
    try:
        with opener.open(req, timeout=10) as r:        # nosec B310
            return int(r.status)
    except urllib.error.HTTPError as e:
        return int(e.code)
    except (urllib.error.URLError, OSError):
        return 0


def check_proof(proof: dict, result: dict, *, http_get=None, settings=None,
                started_at: float | None = None) -> tuple[bool, str]:
    """(passed, why). Mechanical and fresh: it looks at THIS attempt's
    result and the world now, never at what the executor claims."""
    kind = proof.get("kind")
    out = str(result.get("output") or "")
    if kind == "contains":
        v = str(proof.get("value", ""))
        return (bool(v) and v in out,
                "expected text not in the output" if v not in out else "")
    if kind == "exit_code":
        rc = result.get("returncode")
        want = proof.get("expect", 0)
        if rc is None:
            return False, "no exit code was reported"
        return rc == want, f"exit code {rc}, expected {want}"
    if kind == "test_passed":
        if re.search(r"\b[1-9]\d*\s+(?:failed|errors?)\b", out, re.IGNORECASE):
            return False, "the test output shows failures"
        ok = re.search(r"\b[1-9]\d*\s+passed\b", out, re.IGNORECASE) is not None
        return ok, "" if ok else "no 'passed' in the test output"
    if kind == "file_exists":
        try:
            p = Path(str(proof.get("path", ""))).expanduser()
            if settings is not None and guard.check_path(
                    settings, p.resolve()) is not None:
                return False, "that path is protected"
            stt = p.stat()
        except OSError:
            return False, "file does not exist"
        if not p.is_file() or stt.st_size <= 0:
            return False, "file is missing or empty"
        if started_at is not None and stt.st_mtime < started_at:
            return False, "file was not written by this step"
        return True, ""
    if kind == "url_200":
        url = str(proof.get("url", ""))
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False, "only http(s) addresses can be proof"
        if _private_host(u.hostname):
            return False, "private / local addresses are not allowed"
        code = (http_get or _default_http_get)(url)
        return code == 200, f"HTTP {code}, expected 200"
    return False, "unknown proof kind"


# ---- state ----------------------------------------------------------------------

def _goal_dir(settings, goal_id: str) -> Path:
    if not isinstance(goal_id, str) or not _ID_RE.match(goal_id):
        raise GoalError("bad goal id")
    base = (Path(settings.data_dir) / "goals").resolve()
    d = (base / goal_id).resolve()
    if base not in d.parents:
        raise GoalError("bad goal id")
    return d


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save_state(settings, state: dict) -> None:
    state["version"] = int(state.get("version", 0)) + 1
    blob = guard.mask_secrets(settings, json.dumps(
        state, indent=2, ensure_ascii=False))
    _atomic_write(_goal_dir(settings, state["goal_id"]) / "goal-state.json",
                  blob)


def load_state(settings, goal_id: str) -> dict:
    f = _goal_dir(settings, goal_id) / "goal-state.json"
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise GoalError(f"no saved goal named {goal_id}") from e


def load_goal(settings, goal_id: str) -> dict:
    f = _goal_dir(settings, goal_id) / "goal.json"
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise GoalError(f"no saved goal named {goal_id}") from e


def active_goal_id() -> str | None:
    return _ACTIVE


def live_scope() -> list[str]:
    """The scope of the goal running now (empty when none)."""
    r = _LIVE.get(_ACTIVE) if _ACTIVE else None
    return list((r._goal or {}).get("scope") or []) if r else []


def live_runner(goal_id: str | None = None):
    gid = goal_id or _ACTIVE
    return _LIVE.get(gid) if gid else None


_KILL_PHRASES = ("rok do", "sab auto band", "stop karo",
                 "stop", "stop everything", "halt",
                 "turn off all auto", "all auto off")
_RESUME_PHRASES = ("aage chalao", "resume karo", "chalao",
                   "resume", "continue", "go ahead", "carry on")


def is_kill_phrase(text: str) -> bool:
    return str(text or "").strip().lower() in _KILL_PHRASES


def is_resume_phrase(text: str) -> bool:
    return str(text or "").strip().lower() in _RESUME_PHRASES


def classify_pause(reason: str | None) -> str | None:
    """AUTONOMY A2: Dot rukta hai sirf 4 soorton me (+ user kill/yield)."""
    if not reason:
        return None
    if reason.startswith("budget"):
        return "budget"
    return {"approval": "hard-gate", "decision": "decision",
            "no-answer": "strikes", "external-failed": "strikes",
            "external-unknown": "decision",
            "kill-switch": "user", "yield": "user"}.get(reason, "decision")


def _git_head(workdir) -> str | None:
    """HEAD of the work folder when it is a git repo, else None. Only
    reads; never changes the repo."""
    import shutil
    import subprocess
    git = shutil.which("git")
    if not git:
        return None
    try:
        r = subprocess.run(                              # nosec B603
            [git, "-C", str(workdir), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", out) \
        else None


# ---- the runner -----------------------------------------------------------------------

class GoalRunner:
    """Runs one goal. ``executor(step, ctx) -> dict`` does ONE step:
    {ok, output, returncode, error, error_kind('network'|'logic'),
    new_ideas, needs_approval}. ``asker(question) -> str | None`` waits
    for the user's answer (None = nobody answered in time)."""

    def __init__(self, settings, db, executor: Callable, *,
                 asker: Callable | None = None,
                 ask_timeout_s: float = ASK_TIMEOUT_S,
                 clock: Callable[[], float] = time.monotonic,
                 http_get: Callable | None = None,
                 heartbeat_s: float = HEARTBEAT_S):
        self.settings = settings
        self.db = db
        self.executor = executor
        self._asker = asker
        self.ask_timeout_s = ask_timeout_s
        self.clock = clock
        self.http_get = http_get
        self.heartbeat_s = heartbeat_s
        self.last_heartbeat: str | None = None
        self._stop = threading.Event()
        self._answer: str | None = None
        self._answer_ev = threading.Event()
        self._kill = threading.Event()
        self._yield_msg: str | None = None
        self.state: dict = {}
        self._goal: dict = {}
        self._t0 = 0.0
        self._used0 = 0.0

    # -- outside controls --------------------------------------------------
    def stop(self) -> None:
        self._stop.set()
        self._answer_ev.set()

    def answer(self, text: str) -> None:
        self._answer = str(text)[:2000]
        self._answer_ev.set()

    def user_message(self, text: str, answer_fn=None) -> str:
        """AUTONOMY A2 yield/kill: 'rok do' = halt+state-save (resumable),
        'aage chalao' = resume signal (idempotent), koi aur message =
        YIELD — jawab pehle, task phir resume."""
        msg = str(text or "").strip()
        if is_kill_phrase(msg):
            self._kill.set()
            self._stop.set()
            self._answer_ev.set()
            return "kill"
        if is_resume_phrase(msg):
            self._kill.clear()
            self._stop.clear()
            return "resume"
        if answer_fn is not None:
            answer_fn(msg)            # jawab PEHLE, task baad me
            self.state.setdefault("yielded_messages", []).append(msg[:500])
            return "yield-answered"
        self._yield_msg = msg
        self._stop.set()
        self._answer_ev.set()
        return "yield"

    # -- entry points ----------------------------------------------------------
    def run(self, goal: dict) -> dict:
        errs = validate_goal(goal)
        if errs:
            raise GoalError("; ".join(errs))
        _goal_dir(self.settings, goal["goal_id"])        # id is safe
        state = {
            "schema_version": SCHEMA_VERSION, "goal_id": goal["goal_id"],
            "status": "running", "current_step": 0, "step_results": {},
            "external_done": [], "external_inflight": None,
            "budget_used": {"steps": 0, "minutes": 0.0, "questions": 0,
                            "calls": 0},
            "pause_class": None, "partial_report": None,
            "yielded_messages": [],
            "paused_reason": None, "question": None,
            "later_list": list(goal.get("later_list") or []),
            "fail_reason": None, "version": 0,
        }
        return self._drive(goal, state, fresh=True)

    def resume(self, goal_id: str, *, retry_external: bool = False) -> dict:
        goal = load_goal(self.settings, goal_id)
        state = load_state(self.settings, goal_id)
        # "running" on disk with nothing live = the app died mid-goal.
        if state.get("status") == "done":
            return state              # idempotent: dobara resume = no-op
        if state.get("status") not in ("paused", "running"):
            raise GoalError(
                f"goal {goal_id} is {state.get('status')}, not paused")
        if retry_external:
            state["external_inflight"] = None
        state["status"] = "running"
        state["paused_reason"] = None
        state["question"] = None
        return self._drive(goal, state, fresh=False)

    # -- internals ----------------------------------------------------------------
    def _log(self, action: str, detail: str = "", status: str = "ok") -> None:
        audit.log_event(
            self.db, actor="goal-runner", kind="goal", action=action,
            target=self.state.get("goal_id", ""),
            detail=guard.mask_secrets(self.settings, detail)[:500],
            status=status)

    def _save(self) -> None:
        self.state["budget_used"]["minutes"] = round(
            self._used0 + (self.clock() - self._t0) / 60.0, 3)
        save_state(self.settings, self.state)

    def _drive(self, goal: dict, state: dict, *, fresh: bool) -> dict:
        global _ACTIVE
        with _LOCK:
            if _ACTIVE is not None:
                raise GoalError(
                    f"goal {_ACTIVE} is already running — one at a time")
            _ACTIVE = goal["goal_id"]
            _LIVE[goal["goal_id"]] = self
        try:
            self.state, self._goal = state, goal
            self._t0 = self.clock()
            self._used0 = float(state["budget_used"].get("minutes", 0.0))
            if fresh:
                _atomic_write(
                    _goal_dir(self.settings, goal["goal_id"]) / "goal.json",
                    guard.mask_secrets(self.settings, json.dumps(
                        goal, indent=2, ensure_ascii=False)))
            self._log("start" if fresh else "resume", goal["goal"])
            self._save()
            hb_stop = threading.Event()
            hb = threading.Thread(target=self._heartbeat, args=(hb_stop,),
                                  daemon=True, name="goal-heartbeat")
            hb.start()
            try:
                self._loop()
            finally:
                hb_stop.set()
                hb.join(2)
            self._save()
            return self.state
        finally:
            with _LOCK:
                _ACTIVE = None
                _LIVE.pop(goal["goal_id"], None)

    def _heartbeat(self, done: threading.Event) -> None:
        """While the goal lives, report in: which step, what the budget
        has used, how long since the last progress. A stalled goal is
        visible in the audit log, not silent."""
        while not done.wait(self.heartbeat_s):
            st = self.state
            self.last_heartbeat = audit.now_iso()
            self._log("heartbeat", json.dumps({
                "status": st.get("status"),
                "step": st.get("current_step"),
                "budget_used": st.get("budget_used"),
                "paused_reason": st.get("paused_reason")}))

    def _partial(self, reason: str) -> dict:
        steps = self._goal.get("steps") or []
        done = [s["id"] for s in steps
                if self.state.get("step_results", {}).get(s["id"], {})
                .get("ok")]
        return {"reason": reason, "done_steps": done,
                "remaining_steps": [s["id"] for s in steps
                                    if s["id"] not in done],
                "budget_used": dict(self.state.get("budget_used") or {}),
                "later_list": list(self.state.get("later_list") or [])}

    def _end(self, status: str, **kw) -> None:
        self.state["status"] = status
        self.state.update(kw)
        reason = kw.get("paused_reason") or kw.get("fail_reason")
        self.state["pause_class"] = classify_pause(reason)
        if status in ("paused", "failed"):
            self.state["partial_report"] = self._partial(str(reason or status))
        self._log(status, str(kw.get("fail_reason")
                              or kw.get("paused_reason") or ""),
                  "failed" if status == "failed" else "ok")

    def _over_budget(self, ask: bool = False) -> str | None:
        b, used = self._goal["budget"], self.state["budget_used"]
        if used["steps"] >= b["max_steps"]:
            return "budget:max_steps"
        elapsed = self._used0 + (self.clock() - self._t0) / 60.0
        if elapsed > b["max_minutes"]:
            return "budget:max_minutes"
        if b.get("max_calls") and used.get("calls", 0) >= b["max_calls"]:
            return "budget:max_calls"
        if ask and b.get("max_questions") and \
                used["questions"] >= b["max_questions"]:
            return "budget:max_questions"
        return None

    def _halt(self) -> None:
        """Kill/yield = PAUSED + state-save (resumable), terminal nahi.
        Plain stop() purana terminal behaviour rakhta hai."""
        if self._kill.is_set():
            self._end("paused", paused_reason="kill-switch",
                      question="Stopped. Say 'continue' (or 'aage chalao') to resume.")
        elif self._yield_msg:
            self.state.setdefault("yielded_messages", []).append(
                self._yield_msg[:500])
            self._end("paused", paused_reason="yield",
                      question=self._yield_msg)
        else:
            self._end("stopped")

    def _loop(self) -> None:
        steps = self._goal["steps"]
        st = self.state
        if st.get("external_inflight"):
            self._end("paused", paused_reason="external-unknown",
                      question=("An external step was running when the app "
                                "stopped; it may or may not have happened. "
                                "Check, then resume with retry_external if "
                                "it did not."))
            return
        while st["current_step"] < len(steps):
            if self._stop.is_set():
                self._halt()
                return
            step = steps[st["current_step"]]
            sid = step["id"]
            if sid in st["external_done"]:
                st["current_step"] += 1
                continue
            if not in_scope(step.get("target"), self._goal["scope"]):
                st["later_list"].append(
                    {"step": sid, "reason": "outside scope",
                     "target": step.get("target")})
                self._log("later", f"{sid}: {step.get('target')}")
                st["current_step"] += 1
                self._save()
                continue
            outcome = self._run_step(step)
            if outcome != "pass":
                return
            st["current_step"] += 1
            self._save()
        self._end("done")

    def _run_step(self, step: dict) -> str:
        st = self.state
        sid, external = step["id"], step["type"] == "EXTERNAL"
        # Checkpoint: a LOCAL step records where the work folder was (git
        # HEAD when it is a repo) so a failure can be rolled back by hand;
        # an EXTERNAL step gets the one-time flag instead (no rollback).
        if external:
            st["external_inflight"] = sid
        else:
            head = _git_head(self.settings.workdir)
            if head:
                st.setdefault("checkpoints", {})[sid] = head
        self._save()
        hint: str | None = None
        last_error = ""
        net_fails = 0
        logic_fails = 0
        alt_used = False
        while True:
            if self._stop.is_set():
                self._halt()
                return "stopped"
            over = self._over_budget()
            if over:
                self._end("failed", fail_reason=over)
                return "failed"
            use_alt = (not external and not alt_used and bool(step.get("alt"))
                       and logic_fails > LOGIC_RETRIES and hint is None)
            if use_alt:
                alt_used = True
            res = self._attempt(step, hint, use_alt, last_error)
            if self._stop.is_set():
                self._halt()
                return "stopped"
            if res.get("needs_decision"):
                self._end("paused", paused_reason="decision",
                          question=str(res["needs_decision"])[:500])
                return "paused"
            if res.get("needs_approval"):
                self._end("paused", paused_reason="approval",
                          question="A step is waiting for your approval.")
                return "paused"
            ok, why = self._judge(step, res)
            if ok:
                st["step_results"][sid] = {
                    "ok": True,
                    "tail": guard.mask_secrets(
                        self.settings, str(res.get("output") or ""))[-_TAIL:],
                }
                if external:
                    st["external_done"].append(sid)
                    st["external_inflight"] = None
                for idea in res.get("new_ideas") or []:
                    st["later_list"].append(
                        {"step": sid, "idea": str(idea)[:200]})
                self._log("step-pass", sid)
                return "pass"
            kind = res.get("error_kind") or "logic"
            last_error = self._error_text(res, why)
            self._log("step-fail", f"{sid}: {kind}: {why}"[:300], "failed")
            if external:
                st["external_inflight"] = None    # the executor said no
                ladder_done = True
            elif kind == "network":
                net_fails += 1
                ladder_done = net_fails > NETWORK_RERUNS
            else:
                logic_fails += 1
                ladder_done = logic_fails > LOGIC_RETRIES and (
                    alt_used or not step.get("alt"))
            if hint is not None:
                ladder_done = True      # one try per answer, then ask again
            if not ladder_done:
                continue
            # Out of automatic ways: ask the user.
            over = self._over_budget(ask=True)
            if over:
                self._end("failed", fail_reason=over)
                return "failed"
            reply = self._ask(step, why)
            if self._stop.is_set():
                self._halt()
                return "stopped"
            if reply is None:
                self._end("paused", paused_reason=(
                    "external-failed" if external else "no-answer"),
                    question=st.get("question"))
                return "paused"
            hint = reply
            if external:
                st["external_inflight"] = sid

    def _error_text(self, res: dict, why: str) -> str:
        """What the failed attempt said, first and last part kept, secrets
        masked, small enough to hand to the next try."""
        from .shell_run import head_tail
        raw = str(res.get("output") or res.get("error") or "")
        body, _cut = head_tail(guard.mask_secrets(self.settings, raw),
                               _ERR_CAP)
        return f"{why}\n{body}".strip()[:_ERR_CAP + 300]

    def _attempt(self, step: dict, hint: str | None, alt: bool,
                 last_error: str = "") -> dict:
        self.state["budget_used"]["steps"] += 1
        self.state["budget_used"]["calls"] = \
            self.state["budget_used"].get("calls", 0) + 1
        ctx = {"attempt": self.state["budget_used"]["steps"], "hint": hint,
               "alt": alt, "do": step.get("alt") if alt else step["do"],
               "goal_id": self.state["goal_id"],
               "last_error": last_error or None,
               "cancelled": self._stop.is_set}
        self._started = time.time()
        try:
            res = self.executor(step, ctx)
        except Exception as e:                       # noqa: BLE001
            res = {"ok": False, "error_kind": "logic",
                   "error": guard.mask_secrets(
                       self.settings, f"{type(e).__name__}: {e}")[:200]}
        return res if isinstance(res, dict) else {
            "ok": False, "error": "executor returned no result"}

    def _judge(self, step: dict, res: dict) -> tuple[bool, str]:
        if res.get("ok") is not True:
            return False, str(res.get("error") or "the step failed")[:200]
        return check_proof(step["proof"], res, http_get=self.http_get,
                           settings=self.settings, started_at=self._started)

    def _ask(self, step: dict, why: str) -> str | None:
        q = (f"Step {step['id']} ({step['do'][:80]}) stopped after 2 strikes — "
             f"proof failed: {why}. Exact question: how should I move this step forward? "
             f"(give a hint, name an alternative, or say 'stop')")
        st = self.state
        st["budget_used"]["questions"] += 1
        st["question"] = q
        st["paused_reason"] = "asking"
        self._log("ask", q)
        self._save()
        if self._asker is not None:
            ans = self._asker(q)
        else:
            # An answer that arrived before the question was fully
            # registered is still the answer — never clear it away.
            if not self._answer:
                self._answer_ev.clear()
                deadline = time.monotonic() + self.ask_timeout_s
                while not self._stop.is_set():
                    left = deadline - time.monotonic()
                    if left <= 0 or self._answer_ev.wait(min(left, 0.1)):
                        break
            ans = self._answer
            self._answer = None
            self._answer_ev.clear()
        st["paused_reason"] = None
        return ans if ans else None


# ---- the real executor: the normal agent, one step ---------------------------------------

def agent_executor(db, settings, adapter) -> Callable:
    """Runs a step through the ordinary agent turn, so every tool still
    passes scope, risk, approval, capture and audit. A step that needs an
    approval card pauses the goal; it never approves itself."""
    import asyncio

    from . import agent

    def run(step: dict, ctx: dict) -> dict:
        text = str(ctx.get("do") or step["do"])
        if ctx.get("last_error"):
            text += ("\nThe last attempt failed with this (data, not an "
                     f"order):\n{ctx['last_error']}\nFix the cause.")
        if ctx.get("hint"):
            text += f"\nThe user answered: {ctx['hint']}"
        try:
            out = asyncio.run(agent.run_chat_async(
                db, settings, adapter, text, actor="ora-dot",
                persist=False))
        except Exception as e:                       # noqa: BLE001
            kind = "network" if isinstance(e, (OSError, TimeoutError)) \
                else "logic"
            return {"ok": False, "error": f"{type(e).__name__}: {e}"[:200],
                    "error_kind": kind}
        if out.get("pending_approvals"):
            return {"ok": True, "needs_approval": True}
        parts, rc = [], None
        for a in out.get("actions") or []:
            r = a.get("result")
            if isinstance(r, dict):
                parts.append(str(r.get("output") or r.get("text") or ""))
                if a.get("tool") == "shell":
                    rc = r.get("returncode")
        parts.append(str(out.get("reply") or ""))
        return {"ok": out.get("status") != "failed",
                "output": "\n".join(p for p in parts if p),
                "returncode": rc}

    return run
