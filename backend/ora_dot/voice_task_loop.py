"""Lane B — voice task-loop (Teji, 2026-12-18).

Ek voice command ka pura chain, bina koi download / model call ke:

    transcript -> intent -> route (tool/skill) -> execute
               -> milestone events -> detailed final response

Routing nayi nahi hai: ``intent_rules`` (web/note/file/list) hi sach
hai, hard-gate naam ``autonomy.HARD_GATES`` se match karte hain
(test bandha hai). Executor injected hai — live voice me wahi
``run_chat_fn`` agent path, tests me fake. Is module ka kaam sirf
plan, gate, milestone aur sach-wala final hai.

Hard-gate sach (guest haan = NO):
* Money / irreversible delete / public launch / blacklist class ka
  kaam voice se kabhi execute nahi hota — approval card ka tap hi
  approval hai, boli hui "haan" nahi. Guest/member ki haan to
  bilkul nahi, owner ki akeli haan bhi card ka badal nahi hai.
* Blocked command par executor chalta hi nahi.

Fail-honest: executor fail/empty/exception = status "failed",
reply me saaf "nahi hua", kabhi invent kiya "ho gaya" nahi.
Multi-step me beech wala step fail to aage ke steps nahi chalte
aur steps_done/steps_total sach batata hai.
"""

from __future__ import annotations

import re
from datetime import datetime

from . import intent_rules

# autonomy.HARD_GATES ke keys — import yahan nahi (database chain
# kheenchta hai); test dono ko bandh ke rakhta hai, drift = RED.
HARD_GATE_KINDS = (
    "money", "irreversible_delete", "public_launch", "blacklist")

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
_SPLIT = re.compile(
    r"(?i)\s+(?:phir|uske baad|aur phir|and then|then)\s+|\s*;\s*")


def _gate_for(text: str) -> str | None:
    for kind, rx in _GATE_PATTERNS:
        if rx.search(text):
            return kind
    return None


def _route_step(text: str) -> str:
    """Ek step ka route: tool naam ya skill naam (intent_rules sach)."""
    forced = intent_rules.route_override(text)
    if forced:
        return forced
    required = intent_rules.required_tool(text, None)
    if required:
        return required[0]
    return "general-assistant"


def plan_voice_command(transcript: str, role: str = "owner",
                       pending_gate: str | None = None) -> dict:
    """Pure plan — kuch execute nahi karta.

    Returns {intent, route, steps:[{text,route}], gate, fast_reply}.
    route: fast_path | clarify | hard_gate | multi_step | <skill/tool>
    """
    text = (transcript or "").strip()
    role = (role or "guest").strip().lower()

    # Confirmation-only: boli hui haan kabhi approval nahi — guest
    # ki to bilkul nahi, owner ki bhi card-tap ka badal nahi.
    if _CONFIRM_ONLY.match(text):
        gate = pending_gate or "money"
        return {"intent": "confirm", "route": "hard_gate",
                "steps": [], "gate": gate, "fast_reply": None,
                "role": role}
    if not text:
        return {"intent": "empty", "route": "clarify", "steps": [],
                "gate": None, "role": role,
                "fast_reply": "Kuch suna nahi — phir se bolo, "
                              "kya karna hai?"}
    if _STOP.match(text):
        return {"intent": "stop", "route": "fast_path", "steps": [],
                "gate": None, "role": role, "fast_reply": "Ruk gaya."}
    # Greeting fast-path NAHI hai: "hello dot" purana agent turn hai
    # (test_live_voice_loop usi par bandha hai) — todna nahi hai.
    if _TIME.search(text) and len(text.split()) <= 6:
        now = datetime.now().strftime("%I:%M %p").lstrip("0")
        return {"intent": "time_query", "route": "fast_path",
                "steps": [], "gate": None, "role": role,
                "fast_reply": f"Abhi {now} baje hain."}
    if _DATE.search(text) and len(text.split()) <= 7:
        today = datetime.now().strftime("%d %B %Y")
        return {"intent": "date_query", "route": "fast_path",
                "steps": [], "gate": None, "role": role,
                "fast_reply": f"Aaj {today} hai."}

    gate = _gate_for(text)
    if gate:
        return {"intent": "hard_gate_action", "route": "hard_gate",
                "steps": [], "gate": gate, "fast_reply": None,
                "role": role}

    clarify = intent_rules.ambiguous_question(text)
    if clarify:
        return {"intent": "ambiguous", "route": "clarify",
                "steps": [], "gate": None, "role": role,
                "fast_reply": clarify}

    parts = [p.strip() for p in _SPLIT.split(text) if p.strip()]
    steps = [{"text": p, "route": _route_step(p)} for p in parts]
    if len(steps) > 1:
        return {"intent": "multi_step", "route": "multi_step",
                "steps": steps, "gate": None, "fast_reply": None,
                "role": role}
    return {"intent": "task", "route": steps[0]["route"],
            "steps": steps, "gate": None, "fast_reply": None,
            "role": role}


def run_voice_command(transcript: str, role: str = "owner",
                      executor=None, emit=None,
                      pending_gate: str | None = None) -> dict:
    """Pura loop chalao. ``executor(step) -> {status, reply}``;
    ``emit(milestone)`` har milestone par (heard/intent/routed/
    executing/step_done/final). Detailed final dict wapas."""
    milestones: list[dict] = []

    def _emit(kind: str, detail: str) -> None:
        m = {"kind": kind, "detail": detail}
        milestones.append(m)
        if emit is not None:
            emit(m)

    _emit("heard", (transcript or "").strip() or "(khali)")
    plan = plan_voice_command(transcript, role=role,
                              pending_gate=pending_gate)
    _emit("intent", plan["intent"])
    _emit("routed", plan["route"])

    base = {"intent": plan["intent"], "route": plan["route"],
            "gate": plan["gate"], "role": plan["role"],
            "steps_total": len(plan["steps"]), "steps_done": 0,
            "milestones": milestones}

    if plan["route"] == "fast_path":
        _emit("final", plan["fast_reply"])
        return {**base, "status": "done", "reply": plan["fast_reply"],
                "spoken": plan["fast_reply"]}
    if plan["route"] == "clarify":
        _emit("final", plan["fast_reply"])
        return {**base, "status": "clarify",
                "reply": plan["fast_reply"],
                "spoken": plan["fast_reply"]}
    if plan["route"] == "hard_gate":
        who = ("Guest/member ki boli hui haan approval nahi hai. "
               if plan["role"] != "owner" else
               "Boli hui haan approval nahi hai. ")
        reply = (f"Ye {plan['gate']} hard-gate ka kaam hai — voice "
                 f"se execute nahi hoga. {who}Approval card par "
                 f"tap karo, tabhi aage badhega. Abhi kuch nahi "
                 f"kiya gaya.")
        _emit("final", reply)
        return {**base, "status": "blocked", "reply": reply,
                "spoken": "Ye hard-gate ka kaam hai, approval card "
                          "par tap karo."}

    if executor is None:
        reply = ("Kaam samajh gaya par chalane wala executor "
                 "available nahi hai — kaam nahi hua.")
        _emit("final", reply)
        return {**base, "status": "failed", "reply": reply,
                "spoken": "Kaam nahi hua, executor available nahi."}

    replies: list[str] = []
    for i, step in enumerate(plan["steps"], 1):
        _emit("executing",
              f"step {i}/{len(plan['steps'])} via {step['route']}: "
              f"{step['text']}")
        try:
            result = executor(step) or {}
        except Exception as exc:  # noqa: BLE001 — fail-honest, error final me sach bolta hai
            result = {"status": "failed", "reply": "",
                      "error": str(exc)}
        reply_text = str(result.get("reply") or "").strip()
        if result.get("status") in ("failed", "cancelled") \
                or not reply_text:
            done = len(replies)
            detail = result.get("error") or "executor ne jawab nahi diya"
            reply = (f"Kaam pura nahi hua: step {i}/"
                     f"{len(plan['steps'])} ({step['route']}) fail — "
                     f"{detail}. {done} step ho gaye, baaki nahi "
                     f"chalaye gaye.")
            _emit("final", reply)
            return {**base, "status": "failed", "steps_done": done,
                    "reply": reply,
                    "spoken": f"Kaam nahi hua, step {i} par ruk gaya."}
        replies.append(reply_text)
        _emit("step_done", f"step {i}/{len(plan['steps'])} ho gaya")

    reply = "\n".join(replies)
    if len(plan["steps"]) > 1:
        reply = (f"{len(plan['steps'])} steps ho gaye:\n" + reply)
    _emit("final", reply)
    return {**base, "status": "done",
            "steps_done": len(plan["steps"]), "reply": reply,
            "spoken": replies[-1][:200]}
