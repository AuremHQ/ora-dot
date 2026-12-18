"""Voice task-loop (Teji 2026-12-18; V9 pack v1.2, #363 ke upar).

Ek voice command ka pura chain, bina koi download / model call ke:

    transcript -> intent -> route (tool/skill/file/GitHub/browser)
               -> execute -> milestone events -> detailed final
               (proof + next + recap)

Routing nayi nahi hai: ``intent_rules`` (web/note/file/list) hi sach
hai, route naam asal registry ke hain (``skills/*.json`` skill naam,
``skills.KNOWN_TOOLS`` tool naam — test bandha hai, guess nahi),
hard-gate naam ``autonomy.HARD_GATES`` se match karte hain.
Executor injected hai — live voice me wahi ``run_chat_fn`` agent
path, tests me fake. Is module ka kaam plan, gate, milestone,
retry aur sach-wala final hai.

Fast-path: time/date/stop/recap bina executor ke; timer/open-app
fast intent hai (pehla milestone turant, route deterministic —
timer -> ``schedule-task`` skill / ``schedule_task`` tool,
open-app -> ``general-assistant`` gui/shell tools) par asal kaam
executor hi karega, warna fail-honest — jhootha "timer lag gaya /
app khul gaya" kabhi nahi.

Hard-gate sach (V9): money / irreversible delete / public launch /
blacklist class ka kaam voice se tabhi aage badhta hai jab owner
verify ho — HIGH speaker confidence (>= SPEAKER_HIGH, injected;
repo me speaker-ID engine abhi hai hi nahi, caller None bhejta hai
to gate band rehta hai) YA typed PIN verified (PIN kabhi voice se
nahi, kabhi yahan store/log/echo nahi — sirf upstream ka verified
flag; asal PIN prompt Windows Hello hai, ``hello.py``). Guest/
member ke liye dono bhi kaafi nahi. Boli hui "haan" akeli kabhi
approval nahi. Blocked par executor chalta hi nahi. Verified par
bhi downstream agent approval gates apni jagah rehte hain.

Fail-honest + retry: executor fail/empty/exception par wahi step
max ``MAX_RETRIES`` (2) baar phir try hota hai; cancelled/blocked
ya ``retryable: False`` par retry nahi. Phir bhi fail = status
"failed", reply me saaf "nahi hua", kitni attempts hui proof me.
Multi-step me beech wala step fail to aage ke steps nahi chalte.

Barge: beech me bolna (barge-in) task cancel NAHI karta — sirf
awaaz rukti hai, milestone ``barge_ignored`` aata hai, kaam chalta
rehta hai. Cancel sirf explicit stop signal se hota hai.

Milestone budget: pehla milestone (heard) executor se pehle,
<= ``FIRST_MILESTONE_BUDGET_MS`` (2000) — har milestone par
``at_ms``, final me ``first_milestone_ms`` sach timing.
"""

from __future__ import annotations

import re
import time
from datetime import datetime

from . import intent_rules

# autonomy.HARD_GATES ke keys — import yahan nahi (database chain
# kheenchta hai); test dono ko bandh ke rakhta hai, drift = RED.
HARD_GATE_KINDS = (
    "money", "irreversible_delete", "public_launch", "blacklist")

# V9 policy constants (pack v1.2): HIGH speaker band, retry cap,
# pehla milestone budget.
SPEAKER_HIGH = 0.85
MAX_RETRIES = 2
FIRST_MILESTONE_BUDGET_MS = 2000

_GATE_PATTERNS = (
    ("money", re.compile(
        r"(?i)\b(?:pay|payment|kharid|kharido|buy|purchase|order kar|"
        r"paise bhej|transfer kar|checkout)\b")),
    ("irreversible_delete", re.compile(
        r"(?i)\b(?:permanently delete|hamesha ke liye delete|"
        r"saari? files? delete|sab delete|format kar|wipe)\b")),
    ("public_launch", re.compile(
        r"(?i)\b(?:public launch|deploy live|live kar do|"
        r"publish kar|public kar do|launch kar do)\b")),
    ("blacklist", re.compile(
        r"(?i)\b(?:auth|session|billing|vault|secret|"
        r"house rules|system prompt)\b[^.]{0,40}"
        r"\b(?:badlo|change|edit|hatao|delete)\b")),
)

_CONFIRM_ONLY = re.compile(
    r"(?i)^(?:haan|han|yes|ok|okay|bilkul|theek hai|kar do|"
    r"haan kar do|haan bilkul kar do|yes do it)[.! ]*$")
_STOP = re.compile(r"(?i)^(?:ruko|ruk|band karo|stop|chup|bas)[.! ]*$")
_TIME = re.compile(r"(?i)\b(?:time|samay|baje)\b")
_DATE = re.compile(r"(?i)\b(?:date|tarikh|tareekh|aaj ka din)\b")
_RECAP = re.compile(
    r"(?i)^(?:recap|summary batao|kya hua tha|pichla kaam batao|"
    r"recap batao|recap do)[.!? ]*$")
_SPLIT = re.compile(
    r"(?i)\s+(?:phir|uske baad|aur phir|and then|then)\s+|\s*;\s*")
_TIMER = re.compile(
    r"(?i)\b(\d{1,4})\s*(second|seconds|sec|minute|minutes|min|"
    r"hour|hours|ghanta|ghante)\b[^.]{0,30}\btimer\b"
    r"|\btimer\b[^.]{0,30}\b(\d{1,4})\s*"
    r"(second|seconds|sec|minute|minutes|min|hour|hours|ghanta|ghante)\b")
_TIMER_WORD = re.compile(r"(?i)\btimer\b")
_OPEN_APP = re.compile(
    r"(?i)^(?:open|kholo|khol|chalao|launch)\s+"
    r"([a-z0-9][a-z0-9 ._-]{0,30}?)(?:\s+(?:app|application))?[.! ]*$"
    r"|^([a-z0-9][a-z0-9 ._-]{0,30}?)\s+"
    r"(?:kholo|khol|open karo|open kar|chalao|launch karo)[.! ]*$")
# App naam jo asal me web/file hain wo open-app nahi hain.
_NOT_APP = {"youtube", "google", "website", "browser", "file",
            "folder", "note", "notes", "wo", "woh", "ye", "yeh"}
_GITHUB = re.compile(r"(?i)\bgithub\b")
_GITHUB_LIST = re.compile(
    r"(?i)\b(?:repos|repositories)\b[^.]{0,30}"
    r"\b(?:list|dikhao|batao|show)\b"
    r"|\b(?:list|dikhao|batao|show)\b[^.]{0,30}"
    r"\b(?:repos|repositories)\b")
_GITHUB_SCAN = re.compile(
    r"(?i)\b(?:scan|audit|review|check)\b")
_FILE_READ = re.compile(
    r"(?i)\b(?:padho|read|kholo|open)\b[^.]{0,40}"
    r"\b[\w-]+\.[A-Za-z][A-Za-z0-9]{1,5}\b"
    r"|\b[\w-]+\.[A-Za-z][A-Za-z0-9]{1,5}\b[^.]{0,40}"
    r"\b(?:padho|read|kholo|open)\b")
_UNIT_SECONDS = {"second": 1, "seconds": 1, "sec": 1, "minute": 60,
                 "minutes": 60, "min": 60, "hour": 3600,
                 "hours": 3600, "ghanta": 3600, "ghante": 3600}


def _gate_for(text: str) -> str | None:
    for kind, rx in _GATE_PATTERNS:
        if rx.search(text):
            return kind
    return None


def auth_method(role: str, auth: dict | None) -> str | None:
    """Hard-gate khulne ka saboot: owner + HIGH speaker, ya owner +
    typed PIN verified. Raw PIN kabhi auth nahi hai (echo bhi nahi
    hota). Guest/member ke liye hamesha None — fail closed."""
    if (role or "").strip().lower() != "owner" or not auth:
        return None
    conf = auth.get("speaker_confidence")
    if isinstance(conf, (int, float)) and conf >= SPEAKER_HIGH:
        return "speaker_high"
    if auth.get("typed_pin_verified") is True:
        return "typed_pin"
    return None


def _step(text: str, route: str, kind: str,
          tool: str | None = None, skill: str | None = None,
          **extra) -> dict:
    return {"text": text, "route": route, "kind": kind,
            "tool": tool, "skill": skill, **extra}


def _route_step(text: str) -> dict:
    """Ek step ka route — naam asal registry ke (test bandha hai):
    GitHub tool / file tool / browser skill / notes skill / list
    tool / general-assistant fallback."""
    if _GITHUB.search(text):
        if _GITHUB_LIST.search(text):
            return _step(text, "github_list_repos", "github",
                         tool="github_list_repos",
                         skill="general-assistant")
        if _GITHUB_SCAN.search(text):
            return _step(text, "github_scan_repo", "github",
                         tool="github_scan_repo",
                         skill="general-assistant")
        return _step(text, "github_get_repo", "github",
                     tool="github_get_repo",
                     skill="general-assistant")
    forced = intent_rules.route_override(text)
    if forced == "browser-agent":
        return _step(text, forced, "browser", tool="browser_open",
                     skill="browser-agent")
    if forced == "notes-organize":
        return _step(text, forced, "skill", tool="save_note",
                     skill="notes-organize")
    if forced:
        return _step(text, forced, "skill", skill=forced)
    if _FILE_READ.search(text) and not intent_rules.has_web_target(text):
        return _step(text, "read_file", "file", tool="read_file",
                     skill="general-assistant")
    required = intent_rules.required_tool(text, None)
    if required:
        return _step(text, required[0], "file", tool=required[0],
                     skill="general-assistant")
    return _step(text, "general-assistant", "skill",
                 skill="general-assistant")


def _timer_step(text: str) -> dict | None:
    m = _TIMER.search(text)
    if not m:
        return None
    amount = int(m.group(1) or m.group(3))
    unit = (m.group(2) or m.group(4)).lower()
    return _step(text, "schedule-task", "tool", tool="schedule_task",
                 skill="schedule-task",
                 duration_seconds=amount * _UNIT_SECONDS[unit])


def _open_app_step(text: str) -> dict | None:
    if intent_rules.has_web_target(text) or \
            intent_rules.has_local_target(text):
        return None
    m = _OPEN_APP.match(text.strip())
    if not m:
        return None
    app = (m.group(1) or m.group(2) or "").strip().lower()
    app = re.sub(r"\s+(?:app|application)$", "", app).strip()
    if not app or app.split()[0] in _NOT_APP or len(app.split()) > 3:
        return None
    return _step(text, "general-assistant", "tool", tool="gui_click",
                 skill="general-assistant", app=app)


def plan_voice_command(transcript: str, role: str = "owner",
                       pending_gate: str | None = None,
                       auth: dict | None = None) -> dict:
    """Pure plan — kuch execute nahi karta.

    Returns {intent, route, steps:[{text,route,kind,tool,skill}],
    gate, auth, fast_reply, role}.
    route: fast_path | clarify | hard_gate | multi_step |
    <skill/tool naam registry se>
    """
    text = (transcript or "").strip()
    role = (role or "guest").strip().lower()
    method = auth_method(role, auth)

    def plan(intent, route, steps=(), gate=None, fast_reply=None):
        return {"intent": intent, "route": route,
                "steps": list(steps), "gate": gate, "auth": method,
                "fast_reply": fast_reply, "role": role}

    # Confirmation-only: boli hui haan kabhi approval nahi — HIGH
    # speaker/PIN ke saath bhi nahi, kyunki haan me kaam hi nahi hai.
    if _CONFIRM_ONLY.match(text):
        return plan("confirm", "hard_gate",
                    gate=pending_gate or "money")
    if not text:
        return plan("empty", "clarify",
                    fast_reply="Kuch suna nahi — phir se bolo, "
                               "kya karna hai?")
    if _STOP.match(text):
        return plan("stop", "fast_path", fast_reply="Ruk gaya.")
    if _RECAP.match(text):
        return plan("recap", "fast_path")
    # Greeting fast-path NAHI hai: "hello dot" purana agent turn hai
    # (test_live_voice_loop usi par bandha hai) — todna nahi hai.
    if _TIME.search(text) and len(text.split()) <= 6 \
            and not _TIMER_WORD.search(text):
        now = datetime.now().strftime("%I:%M %p").lstrip("0")
        return plan("time_query", "fast_path",
                    fast_reply=f"Abhi {now} baje hain.")
    if _DATE.search(text) and len(text.split()) <= 7:
        today = datetime.now().strftime("%d %B %Y")
        return plan("date_query", "fast_path",
                    fast_reply=f"Aaj {today} hai.")

    gate = _gate_for(text)
    if gate and method is None:
        return plan("hard_gate_action", "hard_gate", gate=gate)

    if _TIMER_WORD.search(text):
        step = _timer_step(text)
        if step is None:
            return plan(
                "timer", "clarify",
                fast_reply="Kitne minute ka timer? "
                           "Jaise bolo: 5 minute ka timer lagao.")
        return plan("timer", "fast_path", steps=[step], gate=gate)
    app_step = _open_app_step(text)
    if app_step is not None:
        return plan("open_app", "fast_path", steps=[app_step],
                    gate=gate)

    clarify = intent_rules.ambiguous_question(text)
    if clarify:
        return plan("ambiguous", "clarify", fast_reply=clarify)

    parts = [p.strip() for p in _SPLIT.split(text) if p.strip()]
    steps = [_route_step(p) for p in parts]
    if len(steps) > 1:
        return plan("multi_step", "multi_step", steps=steps,
                    gate=gate)
    return plan("task", steps[0]["route"], steps=steps, gate=gate)


def _detailed(base: dict, status: str, reply: str, spoken: str,
              proof: list, next_step: str, recap: str) -> dict:
    full = f"{reply}\nProof: {'; '.join(proof)}\nNext: {next_step}"
    return {**base, "status": status, "reply": full,
            "spoken": spoken, "proof": proof,
            "next_step": next_step, "recap": recap}


def run_voice_command(transcript: str, role: str = "owner",
                      executor=None, emit=None,
                      pending_gate: str | None = None,
                      auth: dict | None = None,
                      last_result: dict | None = None,
                      barge_event=None, stop_event=None) -> dict:
    """Pura loop chalao. ``executor(step) -> {status, reply}``;
    ``emit(milestone)`` har milestone par (heard/intent/routed/
    executing/retry/step_done/barge_ignored/final, har ek par
    at_ms). Barge task cancel nahi karta; explicit stop_event
    karta hai. Detailed final dict: proof + next + recap ke saath.
    """
    t0 = time.monotonic()
    milestones: list[dict] = []

    def _emit(kind: str, detail: str) -> None:
        m = {"kind": kind, "detail": detail,
             "at_ms": round((time.monotonic() - t0) * 1000.0, 1)}
        milestones.append(m)
        if emit is not None:
            emit(m)

    _emit("heard", (transcript or "").strip() or "(khali)")
    plan = plan_voice_command(transcript, role=role,
                              pending_gate=pending_gate, auth=auth)
    _emit("intent", plan["intent"])
    _emit("routed", plan["route"])

    first_ms = milestones[0]["at_ms"]
    base = {"intent": plan["intent"], "route": plan["route"],
            "gate": plan["gate"], "role": plan["role"],
            "auth": plan["auth"], "steps": plan["steps"],
            "steps_total": len(plan["steps"]), "steps_done": 0,
            "attempts": 0, "milestones": milestones,
            "first_milestone_ms": first_ms,
            "first_milestone_budget_ms": FIRST_MILESTONE_BUDGET_MS,
            "first_milestone_within_budget":
                first_ms <= FIRST_MILESTONE_BUDGET_MS}
    heard = (transcript or "").strip() or "(khali)"

    def finish(status, reply, spoken, proof, next_step, recap,
               **over):
        _emit("final", status)
        return _detailed({**base, **over}, status, reply, spoken,
                         proof, next_step, recap)

    if plan["intent"] == "recap":
        if not last_result:
            return finish(
                "clarify",
                "Recap ke liye koi pichla kaam nahi hai — pehle "
                "koi command bolo.",
                "Koi pichla kaam nahi hai.",
                [f"heard: {heard}", "last_result: none"],
                "Pehle ek command bolo, phir recap milega.",
                "Recap manga, pichla kaam koi nahi.")
        recap = (
            f"Pichla kaam: intent={last_result.get('intent')}, "
            f"route={last_result.get('route')}, "
            f"status={last_result.get('status')}, "
            f"steps {last_result.get('steps_done')}/"
            f"{last_result.get('steps_total')}. "
            f"{str(last_result.get('reply') or '').splitlines()[0]}")
        return finish(
            "done", recap, recap[:200],
            [f"heard: {heard}",
             f"last route: {last_result.get('route')}",
             f"last status: {last_result.get('status')}"],
            "Agla command bolo.",
            recap)

    if plan["route"] == "fast_path" and not plan["steps"]:
        return finish(
            "done", plan["fast_reply"], plan["fast_reply"],
            [f"heard: {heard}", f"intent: {plan['intent']}",
             "executor: nahi chala (fast-path)"],
            "Agla command bolo.",
            f"{plan['intent']} fast-path se jawab diya.")
    if plan["route"] == "clarify":
        return finish(
            "clarify", plan["fast_reply"], plan["fast_reply"],
            [f"heard: {heard}", f"intent: {plan['intent']}",
             "executor: nahi chala (clarify)"],
            "Sawaal ka jawab bolo, phir kaam chalega.",
            f"{plan['intent']} par clarification manga.")
    if plan["route"] == "hard_gate":
        who = ("Guest/member ki boli hui haan approval nahi hai. "
               if plan["role"] != "owner" else
               "Boli hui haan approval nahi hai. ")
        reply = (f"Ye {plan['gate']} hard-gate ka kaam hai — voice "
                 f"se execute nahi hoga. {who}HIGH speaker verify "
                 f"ya typed PIN, ya approval card par tap karo, "
                 f"tabhi aage badhega. Abhi kuch nahi kiya gaya.")
        return finish(
            "blocked", reply,
            "Ye hard-gate ka kaam hai, HIGH speaker ya typed PIN "
            "chahiye.",
            [f"heard: {heard}", f"gate: {plan['gate']}",
             f"role: {plan['role']}", "auth: none",
             "executor: nahi chala"],
            "Typed PIN dalo ya approval card tap karo.",
            f"{plan['gate']} hard-gate par roka, kuch execute "
            f"nahi hua.")

    if executor is None:
        what = ("timer nahi laga" if plan["intent"] == "timer"
                else "app nahi khula"
                if plan["intent"] == "open_app"
                else "kaam nahi hua")
        reply = (f"Kaam samajh gaya par chalane wala executor "
                 f"available nahi hai — {what}.")
        return finish(
            "failed", reply, f"{what.capitalize()}, executor "
                              f"available nahi.",
            [f"heard: {heard}", f"route: {plan['route']}",
             "executor: none"],
            "Dot agent chalu karke phir bolo.",
            f"{plan['intent']} executor bina fail, {what}.")

    replies: list[str] = []
    attempts = 0
    barge_noted = False
    for i, step in enumerate(plan["steps"], 1):
        if stop_event is not None and stop_event.is_set():
            return finish(
                "cancelled",
                f"Explicit stop mila — kaam roka gaya, step "
                f"{i}/{len(plan['steps'])} nahi chala. "
                f"{len(replies)} step ho gaye the.",
                "Stop mila, kaam roka gaya.",
                [f"heard: {heard}", f"route: {plan['route']}",
                 f"steps {len(replies)}/{len(plan['steps'])}",
                 f"attempts: {attempts}"],
                "Phir se bolna ho to command dobara bolo.",
                f"Stop par cancel, {len(replies)}/"
                f"{len(plan['steps'])} steps hue.",
                steps_done=len(replies), attempts=attempts)
        if barge_event is not None and barge_event.is_set() \
                and not barge_noted:
            barge_noted = True
            _emit("barge_ignored",
                  "barge-in suna, awaaz ruki, task cancel nahi — "
                  "kaam chalta rahega")
        result: dict = {}
        for attempt in range(1, MAX_RETRIES + 2):
            attempts += 1
            _emit("executing" if attempt == 1 else "retry",
                  f"step {i}/{len(plan['steps'])} via "
                  f"{step['route']} attempt {attempt}: "
                  f"{step['text']}")
            try:
                result = executor(step) or {}
            except Exception as exc:  # noqa: BLE001 — fail-honest, error proof me sach bolta hai
                result = {"status": "failed", "reply": "",
                          "error": str(exc)}
            reply_text = str(result.get("reply") or "").strip()
            if result.get("status") not in ("failed", "cancelled",
                                            "blocked") \
                    and reply_text:
                break
            if result.get("status") in ("cancelled", "blocked") \
                    or result.get("retryable") is False \
                    or attempt > MAX_RETRIES:
                break
        reply_text = str(result.get("reply") or "").strip()
        if result.get("status") in ("failed", "cancelled",
                                    "blocked") or not reply_text:
            done = len(replies)
            detail = result.get("error") or \
                "executor ne jawab nahi diya"
            reply = (f"Kaam pura nahi hua: step {i}/"
                     f"{len(plan['steps'])} ({step['route']}) "
                     f"fail — {detail}. Kul {attempts} attempts "
                     f"hue (retry max {MAX_RETRIES}). {done} step "
                     f"ho gaye, baaki nahi chalaye gaye.")
            return finish(
                "failed", reply,
                f"Kaam nahi hua, step {i} par ruk gaya.",
                [f"heard: {heard}", f"route: {plan['route']}",
                 (f"failed step: {i}/{len(plan['steps'])} "
                  f"({step['route']})"), f"attempts: {attempts}",
                 f"error: {detail}"],
                "Wajah theek karke command dobara bolo.",
                f"{plan['route']} step {i} par fail, "
                f"{done}/{len(plan['steps'])} steps hue, "
                f"{attempts} attempts.",
                steps_done=done, attempts=attempts)
        replies.append(reply_text)
        _emit("step_done", f"step {i}/{len(plan['steps'])} ho gaya")

    reply = "\n".join(replies)
    if len(plan["steps"]) > 1:
        reply = (f"{len(plan['steps'])} steps ho gaye:\n" + reply)
    proof = [f"heard: {heard}", f"intent: {plan['intent']}",
             f"route: {plan['route']}",
             "steps: " + ", ".join(
                 f"{s['route']}({s['kind']})"
                 for s in plan["steps"]),
             (f"steps_done: {len(plan['steps'])}/"
              f"{len(plan['steps'])}"), f"attempts: {attempts}"]
    if plan["gate"]:
        proof.append(f"gate: {plan['gate']} auth: {plan['auth']}")
    return finish(
        "done", reply, replies[-1][:200], proof,
        "Agla command bolo, ya recap bolo.",
        f"{plan['intent']} via {plan['route']}: "
        f"{len(plan['steps'])}/{len(plan['steps'])} steps done, "
        f"{attempts} attempts.",
        steps_done=len(plan["steps"]), attempts=attempts)
