"""Claim guardrail — verify, never invent (truthfulness fix, Nov 2026).

The incident (2026-11-26, conversation 103c94113d44): Dot told Teji
"I've opened the GitHub login page" on three turns. The PC audit
proved `browser_open` DID run (status ok, title returned,
`result_chars=0` — the model never read the page), but the page
opened in a hidden Playwright worker: nothing was ever visible to
Teji in chat, the same URL was re-opened on turns 2-3, and turn 2's
reply was byte-identical to turn 1's. So the claim was a TRUE tool
result framed misleadingly — and the code had no check at all between
the reply and the run's `actions` list.

This module is that check, modelled on citations.verify_citations:
an allow-list built from the tool results of THIS turn. It runs in
run_chat_async between the reply being produced and save_message,
for chat AND scheduled runs (it is not gated on actor).

Two rules:
1. A first-person past-tense action claim ("I've opened ...") must
   match an `ok:true` tool result (same tool, same target — URL /
   path / selector). Otherwise the sentence is rewritten to the
   plain truth ("I did not do that — ...").
2. An "opened a page" claim that DOES match a `browser_open` result
   is still reframed to the visible-window truth (headed by default
   since PR #125): the reply says the window is on the user's screen
   and they can take over, with the link.

Structured output gets the same treatment: fields naming files,
moves, downloads, confirmations, or test results are verified
against the tool results; unverified entries are dropped.

F4 (vocabulary truth): verify_vocab checks agent/bot/skill NAMES
in the reply against the live registry (skill names + bot roster
names passed in by the caller, read direct from the registry —
never a fact-sheet). A fabricated name ("mera Muse agent", a
slug skill that is not in the registry) and a parallel-agents
claim are flagged and the sentence is rewritten with the sahi
list / the sequential reality. EXTERNAL names honestly labelled
external pass; a registry name (vision-assistant IS one) passes.
"""

import difflib
import json
import re

# ---------------------------------------------------------------------------
# Offer / handoff markers (the chat -> Browser Agent path, D-2/D-3).
# The marker sentence is appended to the reply deterministically by
# the agent loop, so a later "yes, start it" can be recognised
# without depending on the model quoting it back.
# ---------------------------------------------------------------------------

BROWSER_AGENT_OFFER_MARKER = (
    "I can start the Browser Agent for this — reply 'yes, start it' "
    "and I'll start it."
)

_HANDOFF_CONFIRMATIONS = {
    "yes",
    "yes start it",
    "yes, start it",
    "start it",
    "do it in the browser",
    "yes do it",
    "yes please",
    "yes please start",
    "ok start",
    "ok start it",
    "please start it",
    "yes start",
    "start the browser agent",
    "haan",
    "haan kar do",
    "kar do",
    "haan, kar do",
}

# Words of a complaint about not seeing a page — only an offer trigger
# when the previous assistant message already mentioned a browser
# action (turn 4 of the incident: "i didnt saw any page here in chat
# window ?" after three "I've opened ..." replies).
_PAGE_COMPLAINT_WORDS = (
    "page", "browser", "chat window", "didnt see", "didn't see",
    "didnt saw", "didn't saw", "not see", "cannot see", "cant see",
    "can't see", "where is", "show",
)


def is_handoff_confirmation(message: str, prev_assistant: str) -> bool:
    """True when the user confirms a Browser Agent offer the previous
    assistant message made. A bare 'yes' only counts right after the
    offer marker — never on its own.

    Dec 17 11:07 hijack: the offer marker sat at the end of a weather
    reply, and Teji's NEXT message was a new long task containing the
    words 'open source'. The loose substring match on 'open' read that
    as 'yes, open the browser', so the old weather task restarted as
    Browser run #35 and the new task never reached the model. A real
    confirmation is SHORT ('yes, start it', 'browser kholo'); a long
    message is a new task, whatever words it contains."""
    if BROWSER_AGENT_OFFER_MARKER not in (prev_assistant or ""):
        return False
    text = _normalize(message or "")
    if any(w in text for w in ("nahi", "rehne do", "mat karo", "stop")):
        return False
    if text in _HANDOFF_CONFIRMATIONS:
        return True
    words = text.split()
    if len(words) > 8:
        # Long message = new task, not a confirmation. 'open source',
        # 'start krne se pehle btao', 'browser me login design' inside
        # a real question must never resurrect the offered old task.
        return False
    word_set = set(words)
    if "yes" in word_set and "start" in word_set:
        return True
    # Hinglish / plain ask to open the browser after the offer is a
    # confirmation too ("tum browser kholo main signin krdumga") —
    # the user is telling Dot to open it so they can take over.
    # Whole words / phrases only, never substrings.
    padded = f" {text} "
    return any(f" {s} " in padded for s in (
        "browser", "kholo", "khol do", "open", "signin", "sign in",
        "login", "log in", "shuru", "start"))


_LOOSE_SIGNALS = ("show me", "card")


def wants_browser_offer(message: str, prev_assistant: str,
                        task_signals) -> bool:
    """True when a chat reply should offer the Browser Agent: the
    message itself asks for a browser task, or the user complains
    about not seeing a page after a previous turn claimed a browser
    action."""
    text = (message or "").lower()
    # A file / folder request is for the file tools, never a browser
    # offer. Loose signals ("show me", "card") need a web target.
    # Repo/code scan bhi Browser Agent ka kaam nahi (Teji S1):
    # shell + GitHub tools ka rasta hai. Sirf saaf browser/login/
    # website ask par offer banta hai.
    from . import intent_rules  # local: this module also loads standalone
    if intent_rules.is_file_task(message or ""):
        return False
    if intent_rules.is_code_or_repo_task(message or ""):
        return False
    web = intent_rules.has_web_target(message or "")
    if any(s in text for s in task_signals
           if web or s not in _LOOSE_SIGNALS):
        return True
    prev = (prev_assistant or "").lower()
    mentioned_browser = (
        "opened" in prev or "browser" in prev or "http" in prev
    )
    return bool(mentioned_browser and any(w in text for w in _PAGE_COMPLAINT_WORDS))


# ---------------------------------------------------------------------------
# Action-claim verification
# ---------------------------------------------------------------------------

_URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
# First-person claim: "I / I've / I have" + a past-tense action verb
# in the same sentence. Bare imperatives ("Open your browser ...")
# are instructions to the user, not claims — they never match.
_CLAIM_RE = re.compile(
    r"\b(?:i|i've|i have|ive)\b[^.!?\n]{0,80}?"
    r"\b(opened|open|logged in|signed in|created|wrote|downloaded|"
    r"saved|deleted|moved|scheduled|fixed|sent|clicked|filled|typed|"
    r"read|fetched|checked|ran|executed|listed|retrieved|"
    r"counted)\b",
    re.IGNORECASE,
)

# verb -> tools whose ok:true result can back the claim, and what a
# target looks like. None means no tool in the tree can do it: the
# claim can never verify (there is no move tool, no send tool).
_VERB_TOOLS = {
    "opened": (("browser_open",), "url"),
    "open": (("browser_open",), "url"),
    "logged in": (("browser_fill",), "credential"),
    "signed in": (("browser_fill",), "credential"),
    "created": (("write_file", "save_document", "save_note"), "path"),
    "wrote": (("write_file", "save_document", "save_note"), "path"),
    "downloaded": (("browser_download",), "url"),
    "saved": (("write_file", "save_document", "save_note"), "path"),
    "deleted": (("delete_file",), "path"),
    "moved": ((), "path"),
    "scheduled": (("schedule_task",), None),
    "fixed": (("write_file",), "path"),
    "sent": ((), None),
    "clicked": (("browser_click", "gui_click"), "selector"),
    "filled": (("browser_fill",), "selector"),
    "typed": (("browser_fill", "gui_type"), "selector"),
    # Dec 2026: invented directory listings / "retrieved" results got
    # through because these verbs were not claims at all. "searched" is
    # deliberately NOT here: the app's own honest could-not-verify text
    # starts "I searched the web but ...".
    "listed": (("list_dir",), None),
    "retrieved": (("read_file", "browser_read", "browser_open", "web_search",
                   "search_documents", "search_notes", "list_dir",
                   "gmail_search", "gmail_read"), None),
    "counted": (("list_dir", "read_file", "search_documents",
                 "search_notes", "gmail_search"), None),
    "read": (("read_file", "browser_read", "browser_open",
              "search_documents", "search_notes", "list_dir"), "path"),
    "fetched": (("browser_open", "read_file"), "url"),
    "checked": (("read_file", "browser_read", "browser_open",
                 "search_documents", "search_notes", "list_dir"), None),
    "ran": (("shell",), None),
    "executed": (("shell",), None),
}


def _normalize(text: str) -> str:
    """Lowercase, punctuation to spaces, whitespace collapsed — for
    comparison only, never shown to the user."""
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _norm_url(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def _expand_approval_status(actions):
    """AR-4: an ok approval_status result is read as the approvals it
    lists — an executed one counts as that tool having run ok, a failed
    one as failed, a pending one as waiting. Same source as the card
    itself, so an approval from an EARLIER turn backs a true claim and
    an invented one still has nothing behind it. The status tool alone
    backs nothing (no verb maps to it)."""
    out = []
    for a in actions:
        out.append(a)
        if (not isinstance(a, dict) or a.get("tool") != "approval_status"
                or not isinstance(a.get("result"), dict)
                or a["result"].get("ok") is not True):
            continue
        for row in a["result"].get("approvals") or []:
            if not isinstance(row, dict) or not row.get("tool"):
                continue
            status = row.get("status")
            res = {"executed": {"ok": True},
                   "failed": {"ok": False,
                              "error": str(row.get("error") or "failed")},
                   "pending": {"ok": False, "approval": True}}.get(status)
            if res is None:
                continue
            out.append({"tool": row["tool"],
                        "args": row.get("args") or {}, "result": res})
    return out


def tool_report(actions) -> dict:
    """THE one reading of this turn's tool results. The claim guard,
    the honest fallback reply (summarize_actions) and anything that
    reports what ran all go through here, so they can never disagree.
    Returns {"ok": [...], "failed": [...], "waiting": [...]}."""
    ok, failed, waiting = [], [], []
    for a in _expand_approval_status(actions or []):
        if not isinstance(a, dict) or not isinstance(a.get("result"), dict):
            continue
        r = a["result"]
        if r.get("ok") is True:
            ok.append(a)
        elif r.get("approval"):
            waiting.append(a)
        elif not r.get("ok"):
            failed.append(a)
    return {"ok": ok, "failed": failed, "waiting": waiting}


def _ok_actions(actions):
    return tool_report(actions)["ok"]


_SITE_STOPWORDS = {"ive", "i've", "opened", "open", "the", "page", "a",
                   "an", "for", "you", "to", "it", "that", "this", "login"}


def _open_matches_sentence(sentence, action):
    """A no-URL 'opened' claim names a site in words ('the GitHub
    login page') — it only matches an open of that site. A generic
    'opened the page' matches any open."""
    url = str((action.get("args") or {}).get("url", ""))
    host = _URL_RE.search(url)
    host_text = (host.group(0) if host else url).lower()
    words = [w for w in re.findall(r"[a-z]{3,}", (sentence or "").lower())
             if w not in _SITE_STOPWORDS]
    if not words:
        return True
    return any(w in host_text for w in words)


def _matching_open(actions, url):
    """The ok:true browser_open for this exact URL, if one ran."""
    want = _norm_url(url)
    for a in _ok_actions(actions):
        if a.get("tool") != "browser_open":
            continue
        args = a.get("args") or {}
        if _norm_url(str(args.get("url", ""))) == want:
            return a
    return None


_READ_VERBS = {"read", "checked", "retrieved", "fetched", "counted"}
_PAGE_TOOLS = {"browser_read", "browser_open"}


def _empty_page_only(verb, actions) -> bool:
    """True when this is a 'I read it' claim and the only thing that
    could back it is a page that came back empty (a blank screen or a
    JavaScript app that never rendered)."""
    if verb.lower() not in _READ_VERBS:
        return False
    return any(a.get("tool") in _PAGE_TOOLS
               and (a.get("result") or {}).get("empty") is True
               for a in _ok_actions(actions))


def _rewrite_empty(sentence):
    return ("I could not read that page: it came back empty (it may "
            "still be loading or need JavaScript), so I cannot say what "
            "it contains.")


def _verb_verified(verb, sentence, actions):
    """True when an ok:true tool result backs this claim. A target
    named in the sentence (URL / path) must match the tool's args."""
    tools, target_kind = _VERB_TOOLS.get(verb.lower(), ((), None))
    if not tools:
        return False
    url_m = _URL_RE.search(sentence or "")
    if verb.lower() in ("opened", "open") and not url_m:
        # "I opened hello.txt" with no web address is a FILE claim: a
        # read_file / list_dir result for that file backs it. One
        # source of truth for the reply and the footer.
        want = re.search(r"[`\"']?([/\\\w.\-]+\.[A-Za-z0-9]{1,8})[`\"']?",
                         sentence or "")
        for fa in _ok_actions(actions):
            if fa.get("tool") not in ("read_file", "list_dir"):
                continue
            got = str((fa.get("args") or {}).get("path", "")
                      or (fa.get("result") or {}).get("path", "")).lower()
            if not want or want.group(1).lower() in got:
                return True
    for a in _ok_actions(actions):
        if a.get("tool") not in tools:
            continue
        args = a.get("args") or {}
        result = a.get("result") or {}
        if (a.get("tool") in _PAGE_TOOLS and result.get("empty") is True
                and verb.lower() in _READ_VERBS):
            continue  # an empty page backs no "I read it" claim
        if verb.lower() in ("logged in", "signed in"):
            # Opening a login page is not logging in. Only a
            # credential fill the user authorised counts.
            if args.get("allow_credentials"):
                return True
            continue
        if target_kind == "url" and url_m:
            if _norm_url(str(args.get("url", ""))) == _norm_url(url_m.group(0)):
                return True
            if _norm_url(str(result.get("url", ""))) == _norm_url(url_m.group(0)):
                return True
            continue
        if target_kind == "path":
            # A path named in the sentence must match the tool's path.
            path_m = re.search(r"[`\"']?([/\w.\-]+\.[A-Za-z0-9]{1,8})[`\"']?",
                               sentence or "")
            if path_m:
                want = path_m.group(1).lower()
                got = str(args.get("path", "") or result.get("path", "")).lower()
                if want and want in got:
                    return True
                continue
            return True
        if target_kind == "selector" and verb.lower() in ("clicked", "filled", "typed"):
            return True
        return True
    return False


def _reframe_open(sentence, action):
    """A matched browser_open claim, told honestly: the page opened
    in a visible browser window the user can see and take over."""
    url_m = _URL_RE.search(sentence or "")
    url = url_m.group(0) if url_m else str(
        (action.get("args") or {}).get("url", ""))
    title = str((action.get("result") or {}).get("title") or "").strip()
    if url:
        out = (f"I opened {url} in a visible browser window — it is "
               f"on your screen and you can take over, for example to "
               f"sign in yourself.")
        if title:
            out += f" The page title was '{title}'."
        out += f" Link: {url}."
        return out
    return ("I opened the page in a visible browser window — it is "
            "on your screen and you can take over.")


# A sentence that calls the browser hidden/invisible is wrong: the
# browser is a real window on the user's screen. It is rewritten to the
# truth whatever tool ran, so a stale prompt or a model habit can never
# tell the user they cannot see their own browser.
_HIDDEN_BROWSER_RE = re.compile(
    r"\b(?:hidden|invisible|invisibly)\s+(?:browser|worker|window|tab|page)"
    r"|\b(?:browser|worker|window|tab|page)\b[^.!?\n]{0,40}"
    r"\b(?:hidden|invisible|invisibly|chhupa|chhupi)\b"
    r"|\b(?:browser|worker)\b[^.!?\n]{0,40}\bchhup"
    r"|\bchhup\w*\b[^.!?\n]{0,40}\b(?:browser|worker|window|page)\b",
    re.IGNORECASE)

_VISIBLE_TRUTH = ("The browser is a real, visible window on your screen — "
                  "you can watch every step and take over at any time.")


def _rewrite_unverified(sentence, verb):
    url_m = _URL_RE.search(sentence or "")
    out = ("I did not do that — no tool result in this turn shows "
           "it happened.")
    if url_m:
        out += f" You can open it yourself here: {url_m.group(0)}."
    return out


# A sentence that only SOUNDS like a claim: a plan, a question, a
# condition or a denial ("I can open it", "I will read the file",
# "Should I check?", "I did not open anything"). It never needs tool
# proof, so it is never rewritten.
_NOT_CLAIM_GAP_RE = re.compile(
    r"\b(?:can|could|will|would|should|shall|may|might|must|cannot|can't|"
    r"won't|wouldn't|couldn't|shouldn't|not|never|didn't|don't|haven't|"
    r"hadn't|to|if|whether|how|want|need|plan|going|let|no|none|nothing)\b",
    re.IGNORECASE)
_NOT_CLAIM_LEAD_RE = re.compile(
    r"\b(?:if|when|should|would|could|can|will|shall|do|did|unless|once)"
    r"\W+$", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(r"(;\s+|:\s+|\s+[—–]\s+)")
_LONG_SENTENCE = 100


def _claim_match(sentence: str):
    """The claim match in a sentence, or None. Questions, plans,
    conditions and denials are not claims."""
    if sentence.rstrip().endswith("?"):
        return None
    for m in _CLAIM_RE.finditer(sentence):
        gap = sentence[m.start():m.start(1)]
        gap = re.sub(r"^(?:i've|i have|ive|i)\b", "", gap.strip(),
                     flags=re.IGNORECASE)
        if _NOT_CLAIM_GAP_RE.search(gap):
            continue
        if re.match(r"\s+(?:no|nothing|none)\b", sentence[m.end(1):m.end(1) + 12],
                    re.IGNORECASE):
            continue  # "I opened no files": a denial, not a claim
        if _NOT_CLAIM_LEAD_RE.search(sentence[max(0, m.start() - 16):m.start()]):
            continue
        return m
    return None


def _units(sentence: str) -> list[str]:
    """A long sentence is judged clause by clause, so one false claim
    inside it costs only its own clause, not the whole sentence."""
    if len(sentence) <= _LONG_SENTENCE:
        return [sentence]
    return [x for x in _CLAUSE_SPLIT_RE.split(sentence) if x != ""]


# ---------------------------------------------------------------------------
# F4 vocabulary guard — agent/bot/skill names vs the live registry.
# ---------------------------------------------------------------------------

_VOCAB_STOPWORDS = {
    "the", "this", "that", "my", "our", "your", "an", "one", "main",
    "mera", "meri", "hamara", "hamari", "koi", "ek", "ye", "wo",
    "browser",  # "Browser Agent" = browser-agent skill, slug check below
}
# Slug-style name + agent/bot/skill: "photo-assistant skill".
_VOCAB_SLUG_RE = re.compile(
    r"\b([a-z][a-z0-9]*(?:-[a-z0-9]+)+)\s+(agent|bot|skill)\b", re.IGNORECASE)
# Reverse: "skill photo-assistant hai".
_VOCAB_SLUG_REV_RE = re.compile(
    r"\b(agent|bot|skill)\s+`?([a-z][a-z0-9]*(?:-[a-z0-9]+)+)`?\b", re.IGNORECASE)
# Capitalised name + agent/bot/skill: "Muse agent", "Browser Agent".
_VOCAB_NAME_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9]+)\s+(?i:(agent|bot|skill))\b")
# Possessive + name + agent/bot/skill: "mera Muse agent".
_VOCAB_POSSESSIVE_RE = re.compile(
    r"\b(?:mera|meri|hamara|hamari|my|our)\s+([A-Za-z][\w-]*)\s+"
    r"(agent|bot|skill)\b", re.IGNORECASE)
# Parallel-agents claim: one run at a time is the reality (runs.py).
_VOCAB_PARALLEL_RE = re.compile(
    r"\b(parallel\s+agents?|agents?\s+in\s+parallel|"
    r"agents?\s+running\s+at\s+once|"
    r"multiple\s+agents?\s+simultaneously|"
    r"agents?\s+ek\s+saath|kai\s+agents?\b[^.]{0,40}\bek\s+saath)\b",
    re.IGNORECASE)
_VOCAB_NEGATED_RE = re.compile(
    r"\b(nahi|not|never|no)\b[^.]{0,30}\b(chalte|chalta|hai|hain|"
    r"run|running|exist)\b|\bexternal\b", re.IGNORECASE)
_VOCAB_PARALLEL_TRUTH = (
    "Sach ye hai: parallel agents nahi chalte — ek time par ek "
    "hi run chalta hai, steps sequential (ek ke baad ek) hote "
    "hain, aur multi-agent-workflow EXPERIMENTAL hai.")


def _vocab_sahi_list(skill_names, bot_names) -> str:
    bots_line = ", ".join(bot_names) if bot_names else "Dot"
    skills_line = ", ".join(skill_names) if skill_names else "(registry)"
    return (
        "Sahi list ye hai — Bots: " + bots_line + ".\n"
        "Skills: " + skills_line + ".\n"
        "Iske alawa koi agent, bot ya skill mera nahi hai; Muse "
        "jaise naam EXTERNAL hain, mere nahi.")


def _vocab_name_ok(name: str, kind: str, skill_set, bot_set) -> bool:
    low = name.lower()
    if low in _VOCAB_STOPWORDS:
        return True
    if low in bot_set or low in skill_set:
        return True
    # "Browser Agent" / "Vision Assistant" spoken form of a slug.
    if f"{low}-{kind.lower()}" in skill_set:
        return True
    return low.replace(" ", "-") in skill_set


def verify_vocab(reply, *, skill_names=None, bot_names=None):
    """Flag fabricated agent/bot/skill names + parallel claims.

    skill_names / bot_names come from the live registry at turn
    time (caller reads skills.load_skills() + the bot roster).
    Without them there is nothing to match against, so the reply
    passes unchanged — never guess a registry. Returns
    (new_reply, claims); a flagged sentence is replaced by the
    sahi list (names) or the sequential truth (parallel), the
    rest of the reply stays. Honest EXTERNAL labelling and
    negated parallel claims pass untouched.
    """
    if not isinstance(reply, str) or not reply:
        return reply, []
    skill_names = [str(s) for s in (skill_names or []) if s]
    bot_names = [str(b) for b in (bot_names or []) if b]
    if not skill_names and not bot_names:
        return reply, []
    skill_set = {s.lower() for s in skill_names}
    bot_set = {b.lower() for b in bot_names}
    claims: list[dict] = []
    seen_corrections: set[str] = set()
    out_lines = []
    for line in reply.split("\n"):
        parts = []
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            correction = None
            verb = None
            if (_VOCAB_PARALLEL_RE.search(sentence)
                    and not _VOCAB_NEGATED_RE.search(sentence)):
                correction, verb = _VOCAB_PARALLEL_TRUTH, "vocab:parallel"
            elif not _VOCAB_NEGATED_RE.search(sentence):
                bad = None
                for rx, name_i, kind_i in (
                        (_VOCAB_SLUG_RE, 1, 2),
                        (_VOCAB_SLUG_REV_RE, 2, 1),
                        (_VOCAB_POSSESSIVE_RE, 1, 2),
                        (_VOCAB_NAME_RE, 1, 2)):
                    for m in rx.finditer(sentence):
                        if not _vocab_name_ok(m.group(name_i),
                                              m.group(kind_i),
                                              skill_set, bot_set):
                            bad = m.group(name_i)
                            break
                    if bad:
                        break
                if bad:
                    correction = _vocab_sahi_list(skill_names, bot_names)
                    verb = f"vocab:{bad}"
            if correction is None:
                parts.append(sentence)
                continue
            claims.append({"sentence": sentence, "verb": verb,
                           "outcome": "rewritten"})
            if correction in seen_corrections:
                continue
            seen_corrections.add(correction)
            parts.append(correction)
        out_lines.append(" ".join(p for p in parts if p != ""))
    return "\n".join(out_lines), claims


def verify_reply(reply: str, actions) -> tuple[str, list[dict]]:
    """Check every first-person action claim in the reply against the
    run's tool results. Returns (new_reply, claims) where each claim
    records the sentence, the verb, and what happened to it
    ('kept' / 'reframed' / 'rewritten').

    Surgical: only the false claim itself (one sentence, or one
    clause of a long one) is replaced; the rest of the reply stays as
    written, and the same correction is never repeated in one reply.
    A reply with no claims comes back unchanged.
    """
    if not reply:
        return reply, []
    claims: list[dict] = []
    seen_notes: set[str] = set()
    out_lines = []
    for line in (reply or "").split("\n"):
        new_parts = []
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            pieces = []
            for unit in _units(sentence):
                text = _verify_unit(unit, actions, claims)
                if text in seen_notes:
                    continue  # the same correction twice is noise
                if text.startswith("I did not do that"):
                    seen_notes.add(text)
                pieces.append(text)
            new_parts.append("".join(pieces))
        out_lines.append(" ".join(p for p in new_parts if p != ""))
    return "\n".join(out_lines), claims


# File-truth claims (2026-12-18 comparator incident): the guard only
# knew English first-person claims ("I saved ..."), so a Hinglish /
# status claim — "comparator.py save ho gaya (B3 CODE EXISTS)" —
# sailed through when the card had actually written billing.py, and
# Dot then read its own invented file. A named file + a done-word
# (either order) now needs a matching ok write/read/list result for
# THAT filename in this turn (approval_status rows expand too).
_FILE_NAME_RE = re.compile(
    r"([A-Za-z0-9_.\-]+\.[A-Za-z0-9]{1,8})\b")
_FILE_DONE_RE = re.compile(
    r"(save ho gaya|save hua|save kar diya|ban gaya|bana diya|"
    r"likh diya|code exists|executed|created|written|saved)",
    re.IGNORECASE)
_FILE_NOT_CLAIM_RE = re.compile(
    r"(nahi|banana|banayega|banega|hoga|padega|karna hai|pending|"
    r"will|plan)",
    re.IGNORECASE)
_FILE_PROOF_TOOLS = ("write_file", "save_document", "save_note",
                     "read_file", "list_dir")


def _file_claim_proven(name: str, actions) -> bool:
    want = name.lower()
    for a in _ok_actions(actions):
        args = a.get("args") or {}
        result = a.get("result") or {}
        if a.get("tool") == "shell":
            # A shell step proves only the file it actually named.
            hay = (str(args.get("command") or "") + " "
                   + str(result.get("stdout") or "")).lower()
            if want in hay:
                return True
            continue
        if a.get("tool") not in _FILE_PROOF_TOOLS:
            continue
        for raw in (args.get("path"), result.get("path")):
            if raw and str(raw).replace("\\", "/").rsplit(
                    "/", 1)[-1].lower() == want:
                return True
        for entry in result.get("entries") or []:
            if str(entry).rstrip("/").lower() == want:
                return True
    return False


def _file_claim_check(sentence: str, actions, claims: list):
    """Rewritten sentence for an unproven named-file claim, else None."""
    if not _FILE_DONE_RE.search(sentence or ""):
        return None
    if _FILE_NOT_CLAIM_RE.search(sentence or ""):
        return None
    for m in _FILE_NAME_RE.finditer(sentence or ""):
        name = m.group(1)
        if _file_claim_proven(name, actions):
            continue
        claims.append({"sentence": sentence,
                       "verb": f"file-claim:{name}",
                       "outcome": "rewritten"})
        return (f"{name} abhi disk par verify nahi hua — is turn ke "
                f"tool result me uska save/read proof nahi hai, "
                f"isliye save hone ka claim nahi kar sakta.")
    return None


def _verify_unit(sentence: str, actions, claims: list) -> str:
    """One sentence (or clause): its text after verification."""
    rewritten = _file_claim_check(sentence, actions, claims)
    if rewritten is not None:
        return rewritten
    if _HIDDEN_BROWSER_RE.search(sentence):
        claims.append({"sentence": sentence, "verb": "hidden-browser",
                       "outcome": "reframed"})
        return _VISIBLE_TRUTH
    m = _claim_match(sentence)
    if not m:
        return sentence
    verb = m.group(1).lower()
    url_m = _URL_RE.search(sentence)
    if verb in ("opened", "open"):
        # A file opened with read_file / list_dir: same tool results
        # as the footer, so the claim stands.
        if (not url_m and _verb_verified(verb, sentence, actions)
                and not any(a.get("tool") == "browser_open"
                            for a in _ok_actions(actions))):
            claims.append({"sentence": sentence, "verb": verb,
                           "outcome": "kept"})
            return sentence
        if url_m:
            action = _matching_open(actions, url_m.group(0))
        else:
            action = next(
                (a for a in _ok_actions(actions)
                 if a.get("tool") == "browser_open"
                 and _open_matches_sentence(sentence, a)), None)
        if action is not None:
            claims.append({"sentence": sentence, "verb": verb,
                           "outcome": "reframed"})
            return _reframe_open(sentence, action)
        claims.append({"sentence": sentence, "verb": verb,
                       "outcome": "rewritten"})
        return _rewrite_unverified(sentence, verb)
    if _verb_verified(verb, sentence, actions):
        claims.append({"sentence": sentence, "verb": verb, "outcome": "kept"})
        return sentence
    claims.append({"sentence": sentence, "verb": verb, "outcome": "rewritten"})
    return (_rewrite_empty(sentence) if _empty_page_only(verb, actions)
            else _rewrite_unverified(sentence, verb))


_DATA_VERBS = {"listed", "retrieved", "counted"}


def sync_reply_to_structured(reply, structured):
    """After verify_structured dropped unbacked fields, write the
    cleaned object back into the reply text, so history and the next
    turn never carry the dropped claims. No-op without a JSON object."""
    if not reply or not isinstance(reply, str) or not structured:
        return reply
    from . import skills as _skills
    try:
        raw = _skills._find_json_object(reply)
        if not raw or not isinstance(json.loads(raw), dict):
            return reply
    except (ValueError, RecursionError):
        return reply
    return reply.replace(raw, json.dumps(structured, ensure_ascii=False,
                                         indent=2), 1)


def verify_reply_structured(reply, actions):
    """verify_reply that understands the structured JSON reply.

    Every skill asks the model for one JSON object. Running
    verify_reply on that raw text splices the guard sentence into the
    JSON syntax and breaks it, so structured verification (which drops
    an unbacked ``actions_taken`` entry) never ran. Here the JSON is
    parsed first, each STRING field is verified on its own, and the
    object is written back as valid JSON. Anything that is not a JSON
    object falls back to plain verify_reply. Returns (reply, claims).
    """
    if not isinstance(reply, str):
        return reply, []
    if not reply:
        return verify_reply(reply, actions)
    from . import skills as _skills
    try:
        raw = _skills._find_json_object(reply)
        obj = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        obj = None
    if not isinstance(obj, dict) or not obj:
        return verify_reply(reply, actions)
    claims: list[dict] = []

    def _clean(val, depth=0):
        if isinstance(val, str) and val:
            new_val, c = verify_reply(val, actions)
            if any(x["outcome"] == "rewritten" and x["verb"] in _DATA_VERBS
                   for x in c):
                # An invented listing/result: the sentences that carry
                # the invented data go too, only the honest line stays.
                new_val = "\n".join(
                    _rewrite_unverified(x["sentence"], x["verb"])
                    for x in c if x["outcome"] == "rewritten")
            claims.extend(c)
            return new_val
        if depth >= 20:
            return val
        if isinstance(val, dict):
            return {k: _clean(v, depth + 1) for k, v in val.items()}
        if isinstance(val, list):
            return [_clean(v, depth + 1) for v in val]
        return val

    obj = _clean(obj)
    # Prose around the object is the model's own words: verify it too.
    i = reply.index(raw)
    head, _hc = verify_reply(reply[:i], actions)
    tail, _tc = verify_reply(reply[i + len(raw):], actions)
    claims.extend(_hc)
    claims.extend(_tc)
    return (head + json.dumps(obj, ensure_ascii=False, indent=2) + tail,
            claims)


def summarize_actions(actions, checklist=None) -> str:
    """An honest fallback reply built from the real actions list —
    never a bare 'Done'. Only says 'Done' when at least one action
    actually succeeded, nothing failed or is waiting, AND the
    checklist (when given) is fully done. A tool that ran while the
    checklist is incomplete is progress, not done: the reply says
    itna hua, itna bacha, with the pending count named."""
    rep = tool_report(actions)
    ok, failed, waiting = rep["ok"], rep["failed"], rep["waiting"]
    pending_titles = []
    done_count = 0
    if checklist:
        for item in checklist:
            if isinstance(item, dict):
                title = str(item.get("title") or item.get("id") or "?")
                is_done = item.get("status") == "done" \
                    or item.get("done") is True
            else:
                title, is_done = str(item), False
            if is_done:
                done_count += 1
            else:
                pending_titles.append(title)
    if pending_titles:
        total = done_count + len(pending_titles)
        ran = ""
        if ok:
            names = ", ".join(sorted({a.get("tool", "?") for a in ok}))
            ran = f" These ran: {names}."
        return (f"Not done yet — itna hua: {done_count}/{total} done. "
                f"Itna bacha: {len(pending_titles)} pending — "
                f"{', '.join(pending_titles)}.{ran}")
    if ok and not failed and not waiting:
        names = ", ".join(sorted({a.get("tool", "?") for a in ok}))
        base = f"Done — these ran: {names}."
    elif ok and (failed or waiting):
        names = ", ".join(sorted({a.get("tool", "?") for a in ok}))
        left = len(failed) + len(waiting)
        base = (f"Not done yet — these ran: {names}, but "
                f"{left} step(s) failed or are waiting.")
    elif waiting:
        base = ("I did not finish — a step is waiting for your approval "
                "on its card.")
    elif failed:
        errs = "; ".join(
            str((a.get("result") or {}).get("error", ""))[:120]
            for a in failed[:2])
        base = f"I did not finish — the tool call failed: {errs}" if errs \
            else "I did not finish — the tool call failed."
    else:
        base = "I did not do anything — no tool ran in this turn."
    return base


# ---------------------------------------------------------------------------
# Structured-output verification (same allow-list, field by field)
# ---------------------------------------------------------------------------

def _result_dump(actions) -> str:
    return json.dumps([a.get("result") or {} for a in _ok_actions(actions)],
                      default=str)


def _file_claim_ok(entry, actions, read_ok=False):
    want = str(entry or "").strip().lower()
    if not want:
        return False
    for a in _ok_actions(actions):
        tools = ("read_file",) if read_ok else (
            "write_file", "save_document", "save_note")
        if a.get("tool") not in tools:
            continue
        args = a.get("args") or {}
        result = a.get("result") or {}
        got = (str(args.get("path", "")) or str(result.get("path", ""))).lower()
        if want and (want in got or got.endswith(want)):
            return True
    return False


def verify_structured(structured, actions):
    """Drop structured fields the tool results do not back. Prose
    fields (summary, notes, ...) are not action claims and are kept.
    Returns the cleaned dict, or None when structured is None."""
    if not structured:
        return structured
    cleaned = dict(structured)
    dump = _result_dump(actions)
    ok_tools = {a.get("tool") for a in _ok_actions(actions)}

    def _drop(field):
        cleaned[field] = [] if isinstance(cleaned.get(field), list) else ""

    for field in ("files_written", "files_read"):
        if field in cleaned and isinstance(cleaned[field], list):
            read_ok = field == "files_read"
            cleaned[field] = [e for e in cleaned[field]
                              if _file_claim_ok(e, actions, read_ok=read_ok)]
    if ("file" in cleaned and isinstance(cleaned["file"], str)
            and cleaned["file"] and not _file_claim_ok(cleaned["file"], actions)):
        cleaned["file"] = ""
    if "moves" in cleaned:
        # There is no move tool in the tree: a move list can never
        # verify, so it is never reported as done.
        _drop("moves")
    if "downloads" in cleaned and isinstance(cleaned["downloads"], list):
        kept = []
        for e in cleaned["downloads"]:
            want = str(e or "").strip().lower()
            for a in _ok_actions(actions):
                if a.get("tool") != "browser_download":
                    continue
                fn = str((a.get("result") or {}).get("filename", "")).lower()
                url = str((a.get("args") or {}).get("url", "")).lower()
                if want and (want == fn or want in url or want in fn):
                    kept.append(e)
                    break
        cleaned["downloads"] = kept
    if ("confirmation" in cleaned
            and isinstance(cleaned["confirmation"], str)
            and cleaned["confirmation"] and cleaned["confirmation"] not in dump):
        # Kept under "model said", not dropped outright: the
        # browser-agent Done card (build_summary) shows it there.
        cleaned["model_said"] = {"confirmation": cleaned["confirmation"]}
        cleaned["confirmation"] = ""
    for field in ("test_results", "verification"):
        if (field in cleaned and isinstance(cleaned[field], list)
                and "shell" not in ok_tools):
            cleaned[field] = [e for e in cleaned[field]
                              if str(e or "") in dump]
    if "actions_taken" in cleaned and isinstance(cleaned["actions_taken"], list):
        kept = []
        for e in cleaned["actions_taken"]:
            line = _normalize(str(e or ""))
            if not line:
                continue
            hit = any(t and t.replace("_", " ") in line
                      for t in ok_tools)
            if not hit:
                for a in _ok_actions(actions):
                    args = a.get("args") or {}
                    target = _normalize(str(
                        args.get("url", "") or args.get("path", "")
                        or args.get("selector", "")))
                    if target and target in line:
                        hit = True
                        break
            if hit:
                kept.append(e)
        cleaned["actions_taken"] = kept
    if ("schedule" in cleaned and isinstance(cleaned["schedule"], list)
            and "schedule_task" not in ok_tools):
        cleaned["schedule"] = []
    return cleaned


# ---------------------------------------------------------------------------
# Repeat detection (C-1/C-2/C-3/C-5)
# ---------------------------------------------------------------------------

REPEAT_THRESHOLD = 0.85

REPEAT_REPROMPT = (
    "Your previous answer did not work — the user repeated the "
    "request. Do not repeat it. Do not repeat steps that already "
    "worked. Either use a tool to do the job, offer the Browser "
    "Agent for a web task, or search the web with web_search and "
    "answer from sources."
)

REPEAT_FAILURE = (
    "I could not do that from chat — my last answer did not work and "
    "I will not repeat it. For a web task, say it here in this chat "
    "and I will show the run as a card in this conversation, one "
    "approved step at a time. Or tell me what to do differently."
)


REPEAT_REPROMPT_PLAIN = (
    "Your previous answer did not work — the user repeated the "
    "request. Do not repeat it. Use a tool to do the job (read_file "
    "or list_dir for a file or folder) and answer from its result."
)

REPEAT_FAILURE_PLAIN = (
    "I could not do that — my last answer did not work and I will "
    "not repeat it. Tell me what to do differently, for example the "
    "exact file or folder."
)


def reply_similarity(a: str, b: str) -> float:
    """Normalised similarity between two replies (0..1). The incident's
    turn 2 was byte-identical to turn 1: similarity 1.0."""
    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def is_repeat(reply: str, prev_assistant: str,
              threshold: float = REPEAT_THRESHOLD) -> bool:
    if not reply or not prev_assistant:
        return False
    return reply_similarity(reply, prev_assistant) >= threshold


# No-refusal lane: the phrases the model uses to refuse a question
# the web could answer ("I can't check the weather"). Matched on the
# normalised text, so case and punctuation do not matter. A match
# does NOT prove the question was answerable — it only triggers one
# web search before the refusal stands, so a false positive costs
# one search, never a wrong answer.
WEB_REFUSAL_PHRASES = (
    "i can t check", "i cannot check",
    "i can t look up", "i cannot look up",
    "i can t look that up", "i cannot look that up",
    "i can t browse", "i cannot browse",
    "i can t search", "i cannot search",
    "i can t search the web", "i cannot search the web",
    "i can t access the internet", "i cannot access the internet",
    "i don t have access to the internet",
    "i do not have access to the internet",
    "no internet access",
    "i can t do that from here", "i cannot do that from here",
    "i don t have real time", "i do not have real time",
    "i don t have live", "i do not have live",
)

# Capability refusals (T2, gaps 2/10/11): the model refuses a
# capability, not a lookup — "I don't have direct coding
# capabilities", "I cannot directly change repository visibility",
# "I cannot access or manage social media accounts directly", "I
# don't have direct access to video generation tools". A search
# cannot fix these, so their rescue is the T1 next-step sentence,
# never "search again". The "no direct ... capabilities" shape has
# words in between, so it is a regex, not a fixed phrase — a bare
# "no direct" would also match "no direct flight", which is not a
# refusal at all.
CAPABILITY_REFUSAL_PHRASES = (
    "cannot directly",
    "cannot change repository visibility",
    "don t have direct",
    "do not have direct",
    "cannot access or manage",
    # F1 (T2 repair, reviewer Dec 1 ~09:05): paraphrase shapes the
    # Dec 1 list missed. "have no direct access" and "can t
    # directly" are the two named shapes; the rest cover the other
    # reviewer-listed paraphrases. First-person present-tense forms
    # only ("m not able to", not bare "not able to") so a past-tense
    # failure report ("was not able to open it") does not trip the
    # guardrail, and "have the capability" stays positive-only —
    # only "don't have the capability" is a refusal.
    "have no direct access",
    "can t directly",
    "don t have access to",
    "do not have access to",
    "don t have the capability",
    "do not have the capability",
    "m not able to",
    "am not able to",
    "m unable to",
    "am unable to",
    "can t code",
    "cannot code",
)
CAPABILITY_REFUSAL_PATTERNS = (
    re.compile(r"no direct [a-z ]{0,40}capabilit"),
)

REFUSAL_PHRASES = WEB_REFUSAL_PHRASES + CAPABILITY_REFUSAL_PHRASES

# T1 next-step sentence (house rule 9: say what is missing and what
# happens next — never a bare "I cannot"). The deterministic rescue
# for a non-web refusal: it names the real paths — an approval card
# for a change on this PC, the Browser Agent for a web task — or,
# for an account Dot does not own, says which agent owns it and what
# to ask that agent (F3, T2 repair: the old "hand it to the agent"
# wording promised a handoff channel T9 has not defined yet, so it
# is qualified until then). It deliberately does NOT say "search
# again": a search cannot fix a capability refusal, and it does NOT
# promise the 'yes, start it' trigger, which only works when the
# Browser Agent offer marker was appended.
NEXT_STEP_SENTENCE = (
    "I can't do that part from here — here is what happens next: "
    "tell me the exact step you want, and I will either open an "
    "approval card for it, offer the Browser Agent for a web task, "
    "or I will tell you which agent owns that account and what to "
    "ask it. If it needs a tool I do not have yet, I will say which "
    "one is missing."
)


def is_refusal(reply: str) -> bool:
    """True when the reply refuses to check something live or
    refuses a capability — the shape the structural rescue looks
    for. Either kind triggers a rescue; which kind decides what
    the rescue is (see is_web_refusal / is_capability_refusal)."""
    norm = _normalize(reply)
    if not norm:
        return False
    if any(phrase in norm for phrase in REFUSAL_PHRASES):
        return True
    return any(p.search(norm) for p in CAPABILITY_REFUSAL_PATTERNS)


def is_web_refusal(reply: str) -> bool:
    """True when the reply refuses a lookup the web could answer —
    the kind a search-once retry can fix."""
    norm = _normalize(reply)
    if not norm:
        return False
    return any(phrase in norm for phrase in WEB_REFUSAL_PHRASES)


def is_capability_refusal(reply: str) -> bool:
    """True when the reply refuses a capability, not a lookup —
    the kind whose rescue is the T1 next-step sentence."""
    norm = _normalize(reply)
    if not norm:
        return False
    if any(phrase in norm for phrase in CAPABILITY_REFUSAL_PHRASES):
        return True
    return any(p.search(norm) for p in CAPABILITY_REFUSAL_PATTERNS)


def had_successful_web_search(actions) -> bool:
    """True when a web_search already ran AND returned ok True. A
    FAILED search (ok False) does not count — T2: it must not block
    the rescue, only a successful search does."""
    for a in (actions or []):
        if not isinstance(a, dict) or a.get("tool") != "web_search":
            continue
        result = a.get("result")
        if isinstance(result, dict) and result.get("ok") is True:
            return True
    return False
