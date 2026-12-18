"""The guard fixes a false CLAIM. It never kills the ANSWER.

Why this exists (Dec 15 audit): the claim guard demanded tool proof
from every turn and, on a pasted spec or a "refine this plan" turn,
replaced the whole reply with a canned "I did not do that" line (14
times in one day). Thinking work needs no tool proof. Layers:

1. classify_turn  - rules only, NO model call. A THINKING turn is not
   guarded at all (doubt means thinking: a false pass beats a false
   kill). ACTION and MIXED turns go to layer 2.
2. claim_guard.verify_reply - surgical: only the false claim (one
   sentence or clause) is replaced, the rest of the reply stays.
3. ensure_nonempty - the invariant: if the guard produced an empty or
   canned-only reply, or crashed, or ran over its time budget, the
   ORIGINAL reply ships. A footer line appears ONLY then.
4. Deferral lines are banned (grep test), web work is a card in chat.
5. tests/guard_corpus replays the killed turns on every build.
6. claim_guard.tool_report is the single reading of tool results.
7. Every fire is audited (kind='guard'); daily_report counts them. A
   fire on a THINKING turn is a bug and is a red line in the report.
"""

import re
import time
from dataclasses import dataclass, field

from . import audit, claim_guard

GUARD_BUDGET_S = 5.0

GUARD_FOOTER = (
    "Note: the claim check could not finish on this reply, so it is "
    "shown as written — treat any \"I did ...\" statement in it as "
    "unverified."
)

_PASTE_CHARS = 600
_PASTE_LINES = 6
_EDGE = 220

_THINKING_RE = re.compile(
    r"(?i)\b(?:refine|sahi|salah|plan|spec|review|explain|why|how|kya|kaise|"
    r"kyun|kaunsa|kaun|samjh\w*|summari[sz]e|analy[sz]e|critique|suggest|"
    r"feedback|think|opinion|approach|compare|difference|improve|theek|"
    r"galat|risk|idea|better|should|miss(?:ing)?|batao|bata)\b")
_ACTION_RE = re.compile(
    r"(?i)\b(?:open|kholo|khol|delete|remove|hatao|send|bhejo|bhej|run|"
    r"chalao|save|write|create|banao|download|click|fill|type|schedule|"
    r"move|rename|list|scan|ls|install|merge|deploy|login|sign\s*in|"
    r"read|padho)\b")
_TARGET_RE = re.compile(
    r"(?i)(?:https?://|\b[\w\-]+\.[a-z0-9]{1,5}\b|[A-Za-z]:\\|[~/\\]|"
    r"\bfiles?\b|\bfolders?\b|\bpage\b|\bwebsite\b|\blink\b|\bemail\b|"
    r"\bmail\b|\bbrowser\b)")


# Verbs that change the world: a first-person claim of one is checked
# on EVERY turn, even a casual one. Cognition verbs (read / checked /
# reviewed / looked at) about the user's own pasted text are not.
_DOING = frozenset({
    "opened", "open", "logged in", "signed in", "downloaded", "saved",
    "deleted", "moved", "scheduled", "sent", "clicked", "ran", "executed"})
_FILE_RE = re.compile(
    r"(?i)\b[\w\-]+\.(?:txt|md|py|js|ts|tsx|json|csv|pdf|docx?|xlsx?|html?|"
    r"png|jpe?g|log|ya?ml|toml|sh|exe|zip)\b")


_OBJECT_RE = re.compile(
    r"(?i)\b(?:files?|folders?|pages?|tabs?|emails?|mails?|messages?|"
    r"commands?|scripts?|browser|sites?|websites?|links?|documents?|"
    r"tasks?|calendar|invites?|repos?|repositor\w+)\b")


def has_strong_claim(reply) -> bool:
    """A first-person claim in the reply that needs tool proof: it
    names a world-changing action, a URL or a file."""
    if not isinstance(reply, str) or not reply:
        return False
    for line in reply.split("\n"):
        for sentence in claim_guard._SENTENCE_SPLIT_RE.split(line):
            m = claim_guard._claim_match(sentence)
            if not m:
                continue
            if ((m.group(1).lower() in _DOING
                    and _OBJECT_RE.search(sentence))
                    or claim_guard._URL_RE.search(sentence)
                    or _FILE_RE.search(sentence)):
                return True
    return False


def _edges(text: str) -> str:
    return text[:_EDGE] + "\n" + text[-_EDGE:]


def classify_turn(message, reply="", actions=None) -> str:
    """'thinking' | 'action' | 'mixed'. Pure rules — no model call,
    nothing that can slow the reply. Doubt means thinking."""
    msg = message if isinstance(message, str) else ""
    paste = len(msg) >= _PASTE_CHARS or msg.count("\n") >= _PASTE_LINES
    # On a paste only its head and tail speak for the user: a spec is
    # full of words like "send" and "save" that are not requests.
    head = _edges(msg) if paste else msg
    cue = bool(_THINKING_RE.search(head)) or msg.rstrip().endswith("?")
    # An action request leads the message ("open ...", "please delete
    # ...") or names a concrete target; a verb buried in a list inside
    # a plan ("... 4) merge") is not a request.
    lead = " ".join(head.split()[:6])
    act = bool(_ACTION_RE.search(lead)) or (
        bool(_ACTION_RE.search(head)) and bool(_TARGET_RE.search(head))
        and not cue)
    if paste and cue:
        kind = "thinking"
    elif act and cue:
        kind = "mixed"
    elif act:
        kind = "action"
    else:
        kind = "thinking"
    if kind == "thinking":
        rep = claim_guard.tool_report(actions)
        if rep["ok"] or rep["failed"] or rep["waiting"]:
            kind = "mixed"  # tools ran: claims about them are checked
        elif has_strong_claim(reply):
            kind = "mixed"  # an action claim is checked on any turn
    return kind


_CANNED_RES = (
    re.compile(r"I did not do that — no tool result in this turn shows "
               r"it happened\.(?: You can open it yourself here: \S+)?"),
    re.compile(r"I could not read that page: it came back empty[^.]*\.[^.]*\."),
    re.compile(r"I did not do anything — no tool ran in this turn\.?"),
)


def is_canned_only(text) -> bool:
    """True when nothing but guard boilerplate is left."""
    if not isinstance(text, str) or not text.strip():
        return True
    rest = text
    for rx in _CANNED_RES:
        rest = rx.sub("", rest)
    return re.sub(r"[\W_]+", "", rest) == ""


@dataclass
class GuardOutcome:
    reply: str
    claims: list = field(default_factory=list)
    kind: str = "thinking"
    cut: list = field(default_factory=list)
    footer: bool = False
    crashed: bool = False
    original: str = ""

    @property
    def fired(self) -> bool:
        return bool(self.cut) or self.footer or any(
            c.get("outcome") == "reframed" for c in self.claims)

    def info(self) -> dict:
        return {"turn": self.kind, "fired": self.fired,
                "cut": len(self.cut), "footer": self.footer,
                "crashed": self.crashed}


def _only_false_claims(original: str, claims) -> bool:
    """True when the original reply held nothing but the sentences the
    guard rewrote. Then the correction IS the honest answer."""
    rest = original
    for c in claims or []:
        if c.get("outcome") == "rewritten" and c.get("sentence"):
            rest = rest.replace(str(c["sentence"]), "")
    return re.sub(r"[\W_]+", "", rest) == ""


def ensure_nonempty(original, guarded, kind="action", claims=None,
                    crashed=False) -> GuardOutcome:
    """Layer 3, the invariant: a reply is never lost to the guard.

    - guarded is empty / None (guard crashed, timed out, produced
      nothing) -> the original ships, with the footer.
    - guarded is only boilerplate although the original held real
      content (the guard over-killed) -> the original ships, with
      the footer.
    - guarded is only boilerplate because the original WAS only a
      false claim ("I deleted everything") -> the correction stands.
      Shipping the lie would be worse than a short honest line.
    Otherwise the guarded reply passes untouched, no footer."""
    orig = original if isinstance(original, str) else ""
    broke = not isinstance(guarded, str) or not guarded.strip()
    overkill = (not broke and is_canned_only(guarded)
                and not _only_false_claims(orig, claims))
    if is_canned_only(orig):
        # Nothing real to restore: the original is already only a
        # correction (e.g. the model repeated an earlier one).
        return GuardOutcome(reply=orig if orig.strip() else (guarded or ""),
                            claims=claims or [], kind=kind, original=orig,
                            crashed=crashed)
    if (broke or overkill) and orig.strip():
        return GuardOutcome(
            reply=orig.rstrip() + "\n\n" + GUARD_FOOTER, claims=claims or [],
            kind=kind, footer=True, crashed=crashed, original=orig)
    return GuardOutcome(reply=guarded if isinstance(guarded, str) else orig,
                        claims=claims or [], kind=kind, original=orig,
                        crashed=crashed)


def apply_guard(message, reply, actions, *, skill_names=None,
                bot_names=None) -> GuardOutcome:
    """The whole pipeline for one reply.

    F4: the vocabulary guard (fabricated agent/bot/skill names,
    parallel-agents claims) runs on EVERY turn, thinking included
    — "tumhare agents kaun se hain?" is a thinking turn and is
    exactly where a fabricated name lands. It only rewrites the
    offending sentence; the answer itself is never killed. The
    action-claim guard below keeps its thinking-turn exemption.
    """
    kind = classify_turn(message, reply, actions)
    if not isinstance(reply, str) or not reply:
        return GuardOutcome(reply=reply, kind=kind, original=reply or "")
    vocab_claims: list = []
    if skill_names or bot_names:
        try:
            reply, vocab_claims = claim_guard.verify_vocab(
                reply, skill_names=skill_names, bot_names=bot_names)
        except Exception:  # noqa: BLE001 - vocab must not kill a reply
            vocab_claims = []
    if kind == "thinking":
        out = GuardOutcome(reply=reply, claims=vocab_claims, kind=kind,
                           original=reply)
        out.cut = [str(c.get("sentence", ""))[:120]
                   for c in vocab_claims
                   if c.get("outcome") == "rewritten"]
        return out
    t0 = time.monotonic()
    try:
        guarded, claims = claim_guard.verify_reply_structured(reply, actions)
        claims = vocab_claims + claims
    except Exception:  # noqa: BLE001 - the guard must never take the reply down
        return ensure_nonempty(reply, None, kind=kind, crashed=True)
    if time.monotonic() - t0 > GUARD_BUDGET_S:
        return ensure_nonempty(reply, None, kind=kind, claims=claims)
    out = ensure_nonempty(reply, guarded, kind=kind, claims=claims)
    out.cut = [str(c.get("sentence", ""))[:120] for c in claims
               if c.get("outcome") == "rewritten"]
    return out


def log_fire(db, outcome: GuardOutcome, *, actor: str, cid: str) -> None:
    """Layer 7: one audit row per fire — turn type, what was cut, why."""
    if not outcome.fired:
        return
    if outcome.footer:
        why = "guard crashed, timed out or left nothing: original shipped"
        action = "fail"
    else:
        why = "claim not backed by a tool result in this turn"
        action = "fire"
    cut = "; ".join(outcome.cut)[:300]
    # F4: a vocab-only fire on a thinking turn is by design, not
    # the red line — mark it so daily_report can tell them apart.
    vocab_only = bool(outcome.claims) and all(
        str(c.get("verb", "")).startswith("vocab:")
        for c in outcome.claims if c.get("outcome") == "rewritten")
    audit.log_event(
        db, actor=actor, kind="guard", action=action, target=cid,
        detail=(f"turn={outcome.kind}; vocab={1 if vocab_only else 0}; "
                f"cut={len(outcome.cut)} [{cut}]; why={why}"),
        status="ok")


_TURN_RE = re.compile(r"turn=(\w+)")


def daily_report(db, day: str | None = None) -> dict:
    """Guard fires for one UTC day (default today), by turn type.
    A fire on a THINKING turn is a bug: red_line is True — except
    an F4 vocab-only fire, which runs on thinking turns by design
    and is counted separately, never as the red line."""
    day = day or audit.now_iso()[:10]
    rows = db.query(
        "SELECT action, detail FROM audit_events WHERE kind='guard' "
        "AND ts LIKE ?", (day + "%",))
    by_turn: dict = {}
    fails = 0
    vocab_fires = 0
    for r in rows:
        if r["action"] == "fail":
            fails += 1
        m = _TURN_RE.search(r["detail"] or "")
        t = m.group(1) if m else "unknown"
        if r["action"] == "fire":
            if "vocab=1" in (r["detail"] or ""):
                vocab_fires += 1
                continue
            by_turn[t] = by_turn.get(t, 0) + 1
    return {"day": day, "by_turn": by_turn,
            "total_fires": sum(by_turn.values()),
            "vocab_fires": vocab_fires,
            "fires_on_thinking": by_turn.get("thinking", 0),
            "guard_failures": fails,
            "red_line": by_turn.get("thinking", 0) > 0}
