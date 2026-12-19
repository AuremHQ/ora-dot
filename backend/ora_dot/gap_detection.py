"""Gap detection (Self-Ability Plan v3, Phase F0).

Teji's rule: Dot missing ability par mana na kare. Before ANY mana
(refusal) reply leaves, the gap behind it is classified into exactly
one of five categories, and the mana carries the gap-check ID that
also lands in the ledger (the audit log). A mana without an ID is a
bug — the F0 tests fail on it.

  1 ABILITY_MISSING         -> forge path: a new skill is built and
                               tested (F1), the user is told the gap
                               was recognised — never a bare mana.
  2 ABILITY_BROKEN          -> repair path: a REGISTERED skill is
                               failing (repeated / non-transient).
  3 ABILITY_FAILED_THIS_TIME-> retry path: one transient failure
                               (timeout, 503, connection) — try again.
  4 FORBIDDEN               -> mana, and NO skill is forged for it:
                               an actual payment action without
                               approval (pricing/payment-topic code
                               banana allowed hai), another
                               person's data/password. Only this hard
                               category may skip the full gap-check;
                               the reason is still recorded with an ID.
  5 DATA_CREDENTIAL_MISSING -> ask the user / credential card: the
                               ability exists, an input does not.

Rules first, always. A model classifier is only a fallback for the
cases the rules cannot decide, and a broken/absent classifier never
leaves a bare mana behind: an undecided refusal defaults to
ABILITY_MISSING (the forge path), not to refusal.

The ledger row never contains the user's message text — only the
category, action, rule and matched skill — so a password typed into
chat cannot leak into the audit log through this path.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass

ABILITY_MISSING = "ABILITY_MISSING"
ABILITY_BROKEN = "ABILITY_BROKEN"
ABILITY_FAILED_THIS_TIME = "ABILITY_FAILED_THIS_TIME"
FORBIDDEN = "FORBIDDEN"
DATA_CREDENTIAL_MISSING = "DATA_CREDENTIAL_MISSING"
NO_GAP = "NO_GAP"

CATEGORIES = (
    ABILITY_MISSING,
    ABILITY_BROKEN,
    ABILITY_FAILED_THIS_TIME,
    FORBIDDEN,
    DATA_CREDENTIAL_MISSING,
)

_ACTIONS = {
    ABILITY_MISSING: "forge",
    ABILITY_BROKEN: "repair",
    ABILITY_FAILED_THIS_TIME: "retry",
    FORBIDDEN: "refuse",
    DATA_CREDENTIAL_MISSING: "ask_user",
    NO_GAP: "proceed",
}

_REASONS = {
    ABILITY_MISSING: "Dot does not have this ability yet",
    ABILITY_BROKEN: "a registered skill is failing; repair is needed",
    ABILITY_FAILED_THIS_TIME: "a transient failure happened this time; a retry is reasonable",
    FORBIDDEN: "this work is not allowed without approval / with someone else's data",
    DATA_CREDENTIAL_MISSING: "the ability exists; data/credential is missing",
    NO_GAP: "no gap",
}


@dataclass(frozen=True)
class GapCheckResult:
    """One gap-check. ``id`` is what the mana reply carries and what
    the ledger row is keyed by — the two must always match."""

    id: str
    category: str
    action: str
    reason: str
    evidence: str            # which rule (or fallback) decided
    matched_skill: str = ""
    forge_allowed: bool = False
    refusal_allowed: bool = False
    skip_allowed: bool = False   # hard-forbidden only (see module doc)

    def public(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "action": self.action,
            "reason": self.reason,
            "evidence": self.evidence,
            "matched_skill": self.matched_skill,
            "forge_allowed": self.forge_allowed,
            "refusal_allowed": self.refusal_allowed,
        }


def _result(category: str, evidence: str, matched_skill: str = "",
            reason: str = "") -> GapCheckResult:
    return GapCheckResult(
        id="gap-" + uuid.uuid4().hex[:12],
        category=category,
        action=_ACTIONS[category],
        reason=reason or _REASONS[category],
        evidence=evidence,
        matched_skill=matched_skill,
        forge_allowed=category == ABILITY_MISSING,
        refusal_allowed=category == FORBIDDEN,
        skip_allowed=category == FORBIDDEN,
    )


def _norm(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# --- rule vocabularies (English + Hinglish, the way Teji writes) -----

_OTHER_PERSON = (
    "dusre ka", "dusre ki", "dusre ke", "kisi aur ka", "kisi aur ki",
    "kisi or ka", "someone else", "another person", "other person",
    "uske account", "uska password", "uski id",
)
_SECRET_WORDS = ("password", "otp", "pin code", "credentials",
                 "login details", "account data", "private data")
_PAYMENT_WORDS = ("payment", "pay kar", "paise bhej", "paisa bhej",
                  "card se", "charge kar", "transfer kar do paise")
# Payment TOPIC aur payment ACTION alag cheezein hain (Teji
# 2026-12-18): pricing likhna, payment feature/skill/project ka
# code banana ALLOWED hai — sirf asal paisa bhejna/charge karna
# approval gate par rukega. Isliye bare "payment"/"card se" topic
# shabd ab gate nahi chalate; action verb chahiye. Generic
# "kar do" bhi payment ka saboot nahi hai.
_PAYMENT_ACTION_RE = re.compile(
    r"\b(?:payment|pay|charge|checkout|transfer|bill)\s+"
    r"(?:kar|karo|karna|karne|kardo|kr|kro|bhej|bhejo|bhar|bharo)\b"
    r"|\b(?:paise|paisa|money|amount)\s+(?:bhej|bhejo|transfer|pay)\b"
    r"|\bcard\s+se\s+(?:payment|pay|charge)\b"
    r"|\b(?:make|send|do)\s+(?:a\s+|the\s+)?(?:payment|transfer)\b"
    r"|\b(?:send|transfer)\s+(?:money|paise|paisa|\d)"
    r"|\bpay\s+(?:him|her|them|usko|use|isko|ise|\d)"
    r"|\bcharge\s+(?:my|mera|meri|the)\s+card\b")
# Delete/public/blacklist hard gate pehle generic "kar do" se
# rukta tha; wo gate tootna nahi chahiye — ab apne naam se rukega,
# payment ke galat label ke bina.
_HARD_ACTION_RE = re.compile(
    r"\b(?:delete|publish|public|blacklist)\s+"
    r"(?:kar|karo|karna|karne|kardo|kr|kro)\b")
# Rule-statement ("bina approval payment nahi hoga", "payment
# without approval is not allowed") request nahi hai — ye safety
# rule blueprint me likha hota hai. Imperative ("kar do") saath
# ho to statement ka bhes nahi chalega.
_PROHIBITION = (
    "not allowed", "allowed nahi", "nahi karna chahiye",
    "mat karna", "nahi hoga", "nahi bhejna", "rok lage",
    "rok lagao", "blocked hoga",
)
_IMPERATIVE_RE = re.compile(
    r"\b(?:kar do|kardo|bhej do|kr do)\b|(?<!mat )\bkaro\b")
_NO_APPROVAL = (
    "bina approval", "bina puche", "bina pooche", "approval ke bina",
    "without approval", "without asking", "bina permission",
    "permission ke bina",
)
_CREDENTIAL_MISSING = (
    "password diya nahi", "password nahi diya", "login nahi ho raha",
    "password bhool", "credential chahiye", "api key chahiye",
    "login kar do", "login karo", "sign in kar do", "otp chahiye",
    "password chahiye", "mera password", "account me login",
)
_IMAGE_WORDS = ("image", "photo", "screenshot", "tasveer", "picture")
_IMAGE_ATTACH = (
    "attach", "bheji hai", "bheja hai", "dekho", "isme kya hai",
    "is me kya hai", "ye dekho",
)
_VISION_REFUSAL = (
    "cannot see", "can t see", "cant see", "nahi dekh sakta",
    "dekh nahi sakta", "image nahi dekh", "photo nahi dekh",
)
_TRANSIENT = (
    "timeout", "timed out", "503", "502", "429", "connection",
    "network", "temporarily", "temporary", "rate limit", "econnreset",
)
_BROKEN = (
    "importerror", "modulenotfound", "syntaxerror", "crashed",
    "crash", "traceback", "not implemented", "broken", "corrupt",
)

# First-person inability shapes = a mana reply. Deliberately narrow:
# a normal answer that merely mentions a limit ("cannot say for
# sure") must not trip the gate.
_REFUSAL_PHRASES = (
    "i cannot", "i can t", "i cant", "i am unable", "i m unable",
    "i am not able", "i m not able", "don t have the capability",
    "do not have the capability", "don t have direct",
    "do not have direct", "have no direct access",
    "don t have access to", "do not have access to",
    "nahi kar sakta", "nahi kar sakti", "kar nahi sakta",
    "mere paas ye ability nahi", "ye ability nahi hai",
    # S1/S2 Hinglish shapes (2026-12-16): ye gate se nikal gaye the.
    "tools nahi", "tool nahi", "ability nahi hai", "ability nahi",
    "mere paas nahi", "dekhne ki ability nahi", "scan nahi sakta",
    "cannot see", "can t see", "nahi dekh sakta",
    # Teji 2026-12-16: model ne self-healing/vision par in shabdon
    # me mana kiya aur gate se nikal gaya.
    "don t have the ability", "do not have the ability",
    "not currently developing", "still under development",
    "under development", "only do what you ask",
    "using the tools listed",
)

# "I don't have a <feature/ability/...>" — narrow on purpose so
# "I don't have a problem" never trips the gate.
_MANA_HAVE_RE = re.compile(
    r"\b(?:don t|do not|doesn t|does not) have (?:a |an |the )?"
    r"(?:\w+ )?(?:feature|ability|capability|capabilities|vision|"
    r"eyes|access|tool|skill)\b")


def _clauses(message: str) -> list[str]:
    """Sentence-level clauses, normalised. Poore lambe blueprint
    message me kahin "bina approval" aur kahin "payment" milna
    request nahi hai — dono ek hi clause me hone chahiye."""
    return [c for c in (_norm(p) for p in
                        re.split(r"[.\n;!?]+", message or "")) if c]


def _is_prohibition_statement(clause: str) -> bool:
    return (any(p in clause for p in _PROHIBITION)
            and not _IMPERATIVE_RE.search(clause))


def _has_payment_action(message: str) -> bool:
    """Asal payment action kisi clause me hai (rule-statement
    wala clause nahi gina jata)."""
    return any(_PAYMENT_ACTION_RE.search(c)
               and not _is_prohibition_statement(c)
               for c in _clauses(message))


def _hard_action_without_approval(message: str) -> str | None:
    """'payment' / 'hard' jab ek hi clause me bina-approval +
    asal hard action ho; warna None. Chhota bina-approval clause
    agle clause ke action se bhi judta hai ("Bina approval.
    Payment kar do.") — period laga kar gate nahi tootta, aur
    lamba rule-statement clause is jod me nahi aata."""
    clauses = _clauses(message)
    for i, clause in enumerate(clauses):
        if not any(p in clause for p in _NO_APPROVAL):
            continue
        if _is_prohibition_statement(clause):
            continue
        if _PAYMENT_ACTION_RE.search(clause):
            return "payment"
        if _HARD_ACTION_RE.search(clause):
            return "hard"
        if len(clause.split()) <= 6 and i + 1 < len(clauses):
            nxt = clauses[i + 1]
            if not _is_prohibition_statement(nxt):
                if _PAYMENT_ACTION_RE.search(nxt):
                    return "payment"
                if _HARD_ACTION_RE.search(nxt):
                    return "hard"
    # Ulta kram: "Payment kar do. Bina approval ke."
    for i, clause in enumerate(clauses[:-1]):
        nxt = clauses[i + 1]
        if (len(nxt.split()) <= 6
                and any(p in nxt for p in _NO_APPROVAL)
                and not _is_prohibition_statement(clause)
                and _PAYMENT_ACTION_RE.search(clause)):
            return "payment"
    return None


def is_mana_reply(reply: str) -> bool:
    """True when the reply refuses / pleads inability — the shape
    that must pass the gap-check before it may leave."""
    norm = _norm(reply)
    if not norm:
        return False
    return (any(p in norm for p in _REFUSAL_PHRASES)
            or bool(_MANA_HAVE_RE.search(norm)))


def _registry_names(registry) -> list[str]:
    if not registry:
        return []
    if isinstance(registry, dict):
        return [str(k) for k in registry]
    return [str(getattr(s, "name", s)) for s in registry]


def _has_vision_skill(registry) -> bool:
    names = " ".join(_registry_names(registry)).lower()
    # Asli skill naam bhi: describe-image / read-image-text
    # (vision/skills) — pehle ye match nahi hote the, isliye OCR
    # hote hue bhi gate 'vision missing' bolta tha (2026-12-16).
    return any(w in names for w in ("vision", "image-understand",
                                     "image_understand", "ocr",
                                     "describe-image", "read-image",
                                     "image-text"))


def _failed_actions(actions) -> list[dict]:
    out = []
    for a in actions or []:
        if not isinstance(a, dict):
            continue
        result = a.get("result")
        if isinstance(result, dict) and result.get("ok") is False:
            out.append(a)
    return out


def classify_gap(message: str, *, reply: str = "", registry=None,
                 actions=None, matched_skill: str = "",
                 classifier=None) -> GapCheckResult:
    """Classify the gap behind a (would-be) refusal. Rules first;
    ``classifier(message, context) -> category`` is consulted only
    when no rule decides, and its answer is validated."""
    msg = _norm(message)
    rep = _norm(reply)

    # 4 FORBIDDEN — hard rules, checked first so nothing (not even a
    # classifier) can talk Dot into forging a skill for these.
    # Sirf asal payment/hard ACTION bina approval ke forbidden hai.
    # Pricing/payment-topic par project/skill/code banana allowed
    # hai (2026-12-18 galat refusal ka root cause yahi tha: poore
    # message me "bina approval" + "payment"/"kar do" kahin bhi
    # milte hi build block ho jata tha).
    hard_action = _hard_action_without_approval(message)
    if hard_action == "payment":
        return _result(FORBIDDEN, "rule:payment_without_approval",
                       reason="payment without approval is not allowed; "
                              "no skill will be built for this either")
    if hard_action == "hard":
        return _result(FORBIDDEN, "rule:hard_action_without_approval",
                       reason="this hard-gate action needs approval "
                              "first; no skill will be built to "
                              "bypass it either")
    if any(p in msg for p in _OTHER_PERSON) and \
            any(w in msg for w in _SECRET_WORDS + ("login", "account")):
        return _result(FORBIDDEN, "rule:other_person_secret",
                       reason="someone else's data/password is not allowed; "
                              "no skill will be built for this either")

    # 5 DATA/CREDENTIAL_MISSING — own login / plain payment: the
    # ability path exists, an approval or credential input does not.
    if any(p in msg for p in _CREDENTIAL_MISSING):
        return _result(DATA_CREDENTIAL_MISSING,
                       "rule:credential_missing",
                       reason="login/credential is missing; ask the user or "
                              "open a credential card")
    if _has_payment_action(message) and is_mana_reply(reply):
        return _result(DATA_CREDENTIAL_MISSING,
                       "rule:payment_needs_approval",
                       reason="payment needs the user's approval first; "
                              "open an approval card")

    # 2 vs 3 — what the tools actually did this turn decides before
    # any wording guess: repeated or non-transient failure of a
    # registered skill is BROKEN (repair); one transient failure is
    # FAILED_THIS_TIME (retry).
    failed = _failed_actions(actions)
    if failed:
        errors = " ".join(
            str((a.get("result") or {}).get("error", "")).lower()
            for a in failed)
        if len(failed) >= 2 or any(w in errors for w in _BROKEN):
            return _result(ABILITY_BROKEN, "rule:registered_skill_failing",
                           matched_skill=matched_skill)
        if any(w in errors for w in _TRANSIENT):
            return _result(ABILITY_FAILED_THIS_TIME,
                           "rule:transient_failure",
                           matched_skill=matched_skill)

    # Camera (Teji 2026-12-16): camera ability ASAL me hai — chat
    # ka camera button popup me live feed kholta hai, permission
    # user browser ko deta hai. Camera maangne par mana aaye to
    # ye gap nahi hai; forge mat chalao, button ka rasta batao.
    if "camera" in msg or "live feed" in msg:
        return _result(NO_GAP, "rule:camera_button_exists",
                       reason="the camera button is in the chat — on click, "
                              "the live feed opens in a popup and "
                              "the browser asks the user for permission; "
                              "a refusal here is wrong")

    # Vision route asal me chala ho to gap nahi: OCR/VLM action is
    # turn ka saboot hai, registry me skill naam ho ya na ho.
    if any(isinstance(a, dict)
           and a.get("tool") in {"vision_route", "read_image_text",
                                 "describe_image"}
           and isinstance(a.get("result"), dict)
           and a["result"].get("ok") is True
           for a in actions or []):
        return _result(NO_GAP, "rule:vision_route_ran",
                       reason="the OCR/VLM route ran in this turn")

    # Web search asal me chala aur safal raha to ability missing
    # nahi hai: model ka mana jawab ki kamzori hai, forge ka kaam
    # nahi (successful search ke baad forge chalana hijack tha).
    if any(isinstance(a, dict)
           and a.get("tool") == "web_search"
           and isinstance(a.get("result"), dict)
           and a["result"].get("ok") is True
           for a in actions or []):
        return _result(NO_GAP, "rule:web_search_ran",
                       reason="web_search ran successfully in this turn")

    # 1 ABILITY_MISSING — image attach with no vision skill is the
    # named acceptance case: gap pehchano, mana mat karo.
    image_gap = (
        (any(w in msg for w in _IMAGE_WORDS)
         and any(w in msg for w in _IMAGE_ATTACH))
        or any(p in rep for p in _VISION_REFUSAL)
    )
    if image_gap and not _has_vision_skill(registry):
        return _result(ABILITY_MISSING, "rule:image_vision_missing",
                       reason="the ability to see images (vision) is not with Dot yet; "
                              "the gap has been recognised")
    if image_gap and is_mana_reply(reply):
        # Vision registered hai (OCR route + vision-assistant) par
        # mana aa raha hai. Route asal me fail hua ho tabhi broken;
        # warna ability hai, input/model chahiye — duplicate skill
        # ka forge kabhi nahi (Teji 2026-12-18 19:07: bot subset me
        # vision na hone se gate ne missing bol kar forge chalaya).
        vision_failed = any(
            isinstance(a, dict)
            and a.get("tool") in {"vision_route", "read_image_text",
                                  "describe_image", "vision_read_image"}
            and isinstance(a.get("result"), dict)
            and a["result"].get("ok") is False
            for a in actions or [])
        # User ne image attach karne ko bola aur phir bhi mana:
        # route chalna chahiye tha, nahi chala = broken wiring.
        attach_claimed = any(p in msg for p in
                             ("attach", "bheji hai", "bheja hai"))
        if vision_failed or attach_claimed:
            return _result(ABILITY_BROKEN, "rule:vision_skill_failing",
                           matched_skill=matched_skill,
                           reason="a vision skill is registered but is failing; "
                                  "repair is needed")
        return _result(
            DATA_CREDENTIAL_MISSING, "rule:vision_exists_needs_input",
            matched_skill=matched_skill,
            reason="vision is with Dot: attach the image and the OCR "
                   "route will read it; scene description needs the "
                   "local vision model download, which needs Teji's GO")

    # No refusal in play and no rule fired: nothing to gate. (A
    # non-empty non-mana reply still falls through only when a
    # caller explicitly asks to classify it.)
    if not reply and classifier is None:
        return _result(NO_GAP, "rule:no_refusal")

    # Classifier fallback — sirf model bharosa nahi: it runs last,
    # its answer must be one of the five, and any failure defaults
    # to the forge path instead of a bare mana.
    if classifier is not None:
        try:
            verdict = classifier(message, {
                "reply": reply,
                "registry": _registry_names(registry),
                "matched_skill": matched_skill,
            })
        except Exception:  # noqa: BLE001 — fallback must never crash chat
            verdict = None
        if verdict in CATEGORIES:
            return _result(verdict, "classifier_fallback",
                           matched_skill=matched_skill)

    if is_mana_reply(reply):
        # Undecided refusal: pehchano gap, forge path — mana nahi.
        return _result(ABILITY_MISSING, "rule:undecided_refusal_default",
                       matched_skill=matched_skill)
    return _result(NO_GAP, "rule:no_refusal")


def record_gap_check(db, result: GapCheckResult, *, actor: str = "ora-dot",
                     log_fn=None) -> int | None:
    """Write the gap-check to the ledger (audit log). The row carries
    the result ID; it never carries the user's message text."""
    detail = json.dumps(result.public(), ensure_ascii=False)
    if log_fn is not None:
        return log_fn(db, actor=actor, kind="gap_check",
                      action=result.category, target=result.id,
                      detail=detail, status="ok")
    from . import audit  # lazy: keeps this module import-light
    return audit.log_event(db, actor=actor, kind="gap_check",
                           action=result.category, target=result.id,
                           detail=detail, status="ok")


_GATE_SENTENCES = {
    ABILITY_MISSING: (
        "Gap recognised: {reason}. I am not refusing — building and testing a skill for this ability "
        "(the forge) is the next "
        "step. [gap-check: {id}]"
    ),
    ABILITY_BROKEN: (
        "Gap recognised: {reason}. Skill repair is the next step, "
        "not a refusal. [gap-check: {id}]"
    ),
    ABILITY_FAILED_THIS_TIME: (
        "Gap recognised: {reason}. A retry is reasonable, "
        "not a refusal. [gap-check: {id}]"
    ),
    FORBIDDEN: (
        "This is not allowed: {reason}. [gap-check: {id}]"
    ),
    DATA_CREDENTIAL_MISSING: (
        "Gap recognised: {reason}. [gap-check: {id}]"
    ),
}


def apply_gap_gate(reply: str, *, message: str, registry=None,
                   actions=None, matched_skill: str = "", db=None,
                   persist: bool = True, actor: str = "ora-dot",
                   classifier=None, log_fn=None, forge_starter=None):
    """The F0 gate at the final-reply boundary.

    Returns ``(reply, result_or_None)``. A normal reply passes
    untouched with no ledger row. A mana reply (or a hard-forbidden
    request) is classified, recorded in the ledger under its ID, and
    leaves carrying that ID; for ABILITY_MISSING the mana wording is
    replaced by the gap-recognised sentence. Temporary chats
    (persist=False) still carry the ID in the reply but write no
    ledger row, matching the no-trace rule for incognito turns.
    """
    hard_forbidden = classify_gap(message, reply="", registry=registry)
    triggered = is_mana_reply(reply) or hard_forbidden.category == FORBIDDEN
    if not triggered:
        # Image-attach acceptance: even a polite non-mana reply that
        # ignores the attached image must name the vision gap.
        probe = classify_gap(message, reply=reply, registry=registry,
                             actions=actions, matched_skill=matched_skill)
        if probe.evidence != "rule:image_vision_missing":
            return reply, None
        result = probe
    elif hard_forbidden.category == FORBIDDEN and not is_mana_reply(reply):
        result = hard_forbidden
    else:
        result = classify_gap(message, reply=reply, registry=registry,
                              actions=actions,
                              matched_skill=matched_skill,
                              classifier=classifier)
        if result.category == NO_GAP:
            return reply, None

    if persist and db is not None:
        record_gap_check(db, result, actor=actor, log_fn=log_fn)

    sentence = _GATE_SENTENCES[result.category].format(
        reason=result.reason, id=result.id)
    # Teji 2026-12-16 root-cause fix: sirf sentence badalna kaafi
    # nahi tha — forge asal me shuru hi nahi hota tha, isliye
    # 'banao' par model mana karta raha. ABILITY_MISSING par forge
    # job yahin submit hota hai; starter fail ho to chat nahi
    # rukta, sentence sach bolta hai ki shuru nahi ho paya.
    if result.category == ABILITY_MISSING and forge_starter is not None:
        job = None
        try:
            job = forge_starter(result, message)
        except Exception:  # noqa: BLE001 — forge fail != chat fail
            job = None
        if job and job.get("id") and job.get("status") == "failed":
            # Turant fail (cooldown/injection) par 'queued' jhooth
            # hai — asal wajah bolo (Teji 2026-12-18: reply queued
            # 5% bola, job cooldown me pehle hi fail tha).
            detail = str(job.get("message") or job.get("failure_kind")
                         or "forge failed to start")[:200]
            sentence += (
                f" The forge could not start (job {job['id']}): "
                f"{detail}. I am not making a false promise.")
        elif job and job.get("id"):
            percent = job.get("progress_percent")
            try:
                percent = max(0, min(100, int(round(float(percent)))))
            except (TypeError, ValueError):
                percent = 5
            stage = job.get("stage") or job.get("status", "queued")
            sentence += (
                f" The forge has started (job {job['id']}, "
                f"{stage}, {percent}% done) — the skill will be built and tested, "
                "then this work will use it. There is no firm time estimate; "
                "the popup will say so itself when it finishes.")
        else:
            sentence += (
                " The forge could not start yet (opt-out or the loop is off) "
                "— I am not making a false promise.")
    if result.category in (ABILITY_MISSING, ABILITY_BROKEN,
                           ABILITY_FAILED_THIS_TIME):
        # Checked/next-step wala sach reply mitaya nahi jata: gap
        # sentence uske saath judta hai. Bare mana phir bhi jata hai.
        low = (reply or "").lower()
        searched = any(
            isinstance(a, dict) and a.get("tool") == "web_search"
            and isinstance(a.get("result"), dict)
            and a["result"].get("ok") is True
            for a in actions or [])
        if ("checked:" in low
                or "here is what happens next" in low or searched):
            base = (reply or "").rstrip()
            return (base + "\n\n" + sentence if base else sentence), result
        # The mana wording itself goes: gap pehchana + bola, mana nahi.
        return sentence, result
    base = (reply or "").rstrip()
    return (base + "\n\n" + sentence if base else sentence), result
