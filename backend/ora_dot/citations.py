"""Claim-level citations (P2) — verify, never invent.

The model is shown ONLY the passage IDs the tools returned in this
run. The backend checks every ID the model cites against that allowed
set: a cited ID is verified only when it was actually retrieved AND
still resolves to a real passage in the store. A valid ID is NOT a
correct claim — whether the passage supports the claim is checked by
fixtures and by the user reading the excerpt, never by this module.

Missing evidence is said plainly: "Not found in the selected documents".
The backend never attaches an unrelated citation to an answer.

Verified citations are saved in the database (not the in-memory run
registry), so the UI can still open the excerpt after a restart.
"""

import re

from . import claim_guard, documents
from .audit import now_iso
from .database import Database, row_to_dict

CITATION_RE = re.compile(r"\[(d\d+-p\d+)\]")
URL_RE = re.compile(r"https?://[^\s)\"'<>]+")
MISSING_EVIDENCE_TEXT = "Not found in the selected documents"
DOCUMENT_SKILLS = ("document-summarize", "document-draft", "document-compare")


def extract_cited_ids(reply: str) -> list[str]:
    """Passage IDs cited in the reply, in order, de-duplicated."""
    seen: list[str] = []
    for m in CITATION_RE.finditer(reply or ""):
        pid = m.group(1)
        if pid not in seen:
            seen.append(pid)
    return seen


def extract_urls(text: str) -> list[str]:
    """http(s) URLs in a piece of text, in order, de-duplicated.
    Trailing sentence punctuation is stripped — a URL at the end of
    a sentence is the URL, not the URL plus the full stop."""
    seen: list[str] = []
    for m in URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;:!?")
        if url not in seen:
            seen.append(url)
    return seen


def verify_web_sources(reply: str, allowed_urls) -> dict:
    """Check the reply's web links against the run's retrieved set.

    Returns {"web_sources": [verified...], "invalid": [urls...]}.
    A link is verified only when this run actually retrieved it —
    from a web_search result, a browser_open page, or the user's own
    message. A link the model invented is invalid: reported, never
    attached as a source.
    """
    allowed = set(allowed_urls or [])
    verified: list[str] = []
    invalid: list[str] = []
    for url in extract_urls(reply):
        if url in allowed:
            verified.append(url)
        else:
            invalid.append(url)
    return {"web_sources": verified, "invalid": invalid}


def claim_for(reply: str, passage_id_: str) -> str:
    """The claim a citation marker supports: the sentence (or line)
    the marker sits in, with every marker stripped. "" when the
    marker is not in the reply — a claim is never invented."""
    text = reply or ""
    marker = f"[{passage_id_}]"
    at = text.find(marker)
    if at < 0:
        return ""
    start = max(text.rfind(c, 0, at) for c in ".!?\n") + 1
    ends = [text.find(c, at) for c in ".!?\n"]
    ends = [e for e in ends if e >= 0]
    end = min(ends) + 1 if ends else len(text)
    claim = CITATION_RE.sub("", text[start:end])
    claim = " ".join(claim.split()).strip()
    return re.sub(r"\s+([.!?,;:])", r"\1", claim)


def verify_citations(db: Database, reply: str, allowed_ids) -> dict:
    """Check the reply's citations against the run's allowed set.

    Returns {"citations": [verified...], "invalid": [ids...]}.
    A verified citation carries its real excerpt from the store and
    the claim it supports (the sentence the marker sits in), so the
    UI can put the source card under that claim. An ID is invalid
    when it was never retrieved in this run, or when it no longer
    resolves (document gone, file unreadable, index out of range).
    Invalid IDs are reported, never silently attached.
    """
    allowed = set(allowed_ids or [])
    verified: list[dict] = []
    invalid: list[str] = []
    for pid in extract_cited_ids(reply):
        if pid not in allowed:
            invalid.append(pid)
            continue
        resolved = documents.resolve_passage(db, pid)
        if resolved is None:
            invalid.append(pid)
        else:
            resolved["claim"] = claim_for(reply, pid)
            verified.append(resolved)
    return {"citations": verified, "invalid": invalid}


def is_missing_evidence(reply: str, skill_name: str, allowed_ids,
                        rag_mode: bool = False) -> bool:
    """True when the answer says the evidence is missing, or when a
    document skill retrieved no passages at all — nothing could
    support the answer, so no citation is attached to it.

    P0: gated on ``rag_mode``. A casual / general turn is never RAG,
    so it never returns True — the "No sources" note is a document
    answer's note only. Callers pass rag_mode=True when a document
    skill is active, the user explicitly scoped documents, or a
    document search returned passages in this run.
    """
    if not rag_mode:
        return False
    if MISSING_EVIDENCE_TEXT in (reply or ""):
        return True
    return bool(skill_name in DOCUMENT_SKILLS and not allowed_ids and not extract_cited_ids(reply))


# ---------------------------------------------------------------------------
# Web-fact grounding (T3 Stage 1, gap 1)
#
# The Dec 1 GitHub turn: the page fetch SUCCEEDED, yet the model
# still invented a 5th repo ("claude-ai-mcp") and a count of 5. No
# check existed — the claim guard matches only first-person action
# verbs, and verify_web_sources checks only links. This is that
# check, scoped to web-fact turns: for turns where a web_search
# succeeded, every number and proper name the reply asserts must
# appear in the retrieved text (search snippets/titles/URLs, plus
# browser_open/browser_read titles/URLs/text from the same turn).
# A sentence with an ungrounded number or name is replaced with the
# could-not-verify wording (the agent.py:80-83 rule: say what you
# tried and what you could not find), and the mismatch is reported.
#
# Matching rule — EXACT substring on normalised text, never fuzzy.
# Fuzzy matching (a similarity ratio) is the thing most likely to be
# wrong here: it silently passes near-misses ("claude-ai-mcp" vs
# "claude-mcp" would score high) behind an arbitrary threshold.
# Exact matching is deterministic and fails closed: a claim the
# evidence does not state in the same words is flagged, and the
# replacement says "could not verify", never "false".
#
# Known failure modes of this rule (accepted for Stage 1):
# - Paraphrase: a TRUE claim restated in different words is
#   flagged (e.g. the count "4" when no snippet states the number
#   4 — the count must appear in the retrieved text, not just be
#   countable from it). Fail-closed by design.
# - Numbers in prose: a year, a date, or a score the evidence does
#   not state is flagged the same way.
# - Sentence-initial proper names are checked unless the word is a
#   starter ("The", "Today") — a wrong name at the start of a
#   sentence is still caught, but "The" is not.
# - Two-part lowercase slugs without a short part or a digit
#   ("aurem-loop", "fake-repo") are NOT checked: that shape is
#   indistinguishable from an ordinary hyphenated adjective
#   ("well-known", "real-time"). Three-part / digit / short-part
#   slugs ("claude-ai-mcp", "ora-dot", "gpt-4") are checked.
# - Ordinal words ("fifth") are not normalised to digits — only
#   cardinals one..twenty are.
# - The check runs on model text only, before the deterministic
#   appends (Browser Agent offer, next-step sentence): those are
#   backend wording, not model claims. Refusal sentences are
#   skipped outright — they belong to the refusal rescue, not here.
# - A browser_open-only turn is NOT covered: a fetched page title
#   alone rarely states the facts, so checking against it would
#   flag true names too. Stage 1 gates on a successful web_search;
#   the GitHub read tool (T5-read) is what grounds those turns.
# ---------------------------------------------------------------------------

COULD_NOT_VERIFY_TEXT = (
    "I searched the web but could not verify that from the results "
    "I got, so I am leaving it out rather than guessing."
)

_NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14",
    "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20",
}

_FACTS_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_FACTS_NUMBER_RE = re.compile(r"(?<!\w)\d[\d,]*(\.\d+)?")
_FACTS_SLUG_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+")
_FACTS_CAPITAL_RE = re.compile(r"[A-Z][A-Za-z]*")
_FACTS_WORD_RE = re.compile(r"[a-z]+")

# Capitalised words that are not names, so never checked.
_FACTS_NAME_STOPWORDS = {
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday",
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
    "i",
}
# Sentence starters: a sentence-initial starter is not a name.
_FACTS_STARTER_STOPWORDS = _FACTS_NAME_STOPWORDS | {
    "the", "a", "an", "this", "that", "it", "its", "here", "there",
    "today", "yesterday", "tomorrow", "yes", "no", "hello", "hi",
    "thanks", "please", "done",
    # Pronouns / possessives at the start of a sentence ("You asked
    # about 5 repos") and imperative verbs ("See the list at ...")
    # are sentence openers, never proper names.
    "you", "we", "he", "she", "they",
    "my", "your", "his", "her", "our", "their",
    "see", "check", "open", "look", "try", "note", "let", "use",
    "go", "tell", "give", "show", "find", "read",
    # Link labels: a sentence that is only "Source: <url>" states
    # no fact — the link itself is verified by verify_web_sources.
    "source", "link",
}

# Browser page text can be long; only the head is evidence.
_BROWSER_TEXT_CAP = 20000


def _facts_normalize(text: str) -> str:
    """Lowercase, digit-group commas removed, stray dots removed,
    every other run of non-alphanumerics collapsed to one space.
    Applied to BOTH the evidence and the reply tokens, so '48,000'
    matches '48000', '3.2' stays '3.2', and 'claude-ai-mcp' becomes
    the phrase 'claude ai mcp' on both sides."""
    text = (text or "").lower()
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"\.(?!\d)", " ", text)
    text = re.sub(r"(?<!\d)\.", " ", text)
    text = re.sub(r"[^a-z0-9.]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def collect_web_evidence(actions) -> str:
    """Normalised evidence text from this turn's successful web
    reads: web_search titles/snippets/URLs, plus browser_open /
    browser_read titles/URLs/text from the same turn. Returns ""
    when no web_search succeeded — without a successful search
    there is no evidence to check against, and the check must not
    run (a browser_open-only turn is out of Stage 1 scope)."""
    searched = False
    parts: list[str] = []
    for a in (actions or []):
        if not isinstance(a, dict):
            continue
        result = a.get("result")
        if not isinstance(result, dict) or result.get("ok") is not True:
            continue
        tool = a.get("tool")
        if tool == "web_search":
            searched = True
            for r in result.get("results") or []:
                if isinstance(r, dict):
                    for key in ("title", "snippet", "url"):
                        if r.get(key):
                            parts.append(str(r[key]))
        elif tool in ("browser_open", "browser_read"):
            for key in ("title", "url"):
                if result.get(key):
                    parts.append(str(result[key]))
            if result.get("text"):
                parts.append(str(result["text"])[:_BROWSER_TEXT_CAP])
    if not searched:
        return ""
    return _facts_normalize(" ".join(parts))


def _checkable_tokens(sentence: str) -> list[tuple[str, str]]:
    """(surface, canonical) pairs for the numbers and proper names a
    sentence asserts. URLs are stripped first — digits inside a link
    are not number claims (verify_web_sources owns links)."""
    text = URL_RE.sub(" ", sentence or "")
    out: list[tuple[str, str]] = []
    for m in _FACTS_NUMBER_RE.finditer(text):
        surface = m.group(0)
        out.append((surface, surface.replace(",", "")))
    for m in _FACTS_WORD_RE.finditer(text.lower()):
        word = m.group(0)
        if word in _NUMBER_WORDS:
            out.append((word, _NUMBER_WORDS[word]))
    for m in _FACTS_SLUG_RE.finditer(text):
        slug = m.group(0)
        parts = slug.split("-")
        if (any(ch.isdigit() for ch in slug)
                or len(parts) >= 3
                or any(len(p) <= 3 for p in parts)):
            out.append((slug, _facts_normalize(slug)))
    capitals = list(_FACTS_CAPITAL_RE.finditer(text))
    for i, m in enumerate(capitals):
        word = m.group(0)
        low = word.lower()
        if len(word) < 2 or low in _FACTS_NAME_STOPWORDS:
            continue
        if i == 0 and low in _FACTS_STARTER_STOPWORDS:
            continue
        out.append((word, low))
    return out


def _ungrounded_tokens(sentence: str, padded_corpus: str,
                       user_padded: str) -> list[str]:
    """Surface forms of the sentence's numbers/names that appear
    neither in the retrieved evidence nor in the user's own message
    (a number the user supplied is not the model inventing one)."""
    seen: dict[str, str] = {}
    ungrounded: list[str] = []
    for surface, canonical in _checkable_tokens(sentence):
        if canonical in seen:
            continue
        seen[canonical] = surface
        needle = " " + canonical + " "
        if user_padded and needle in user_padded:
            continue
        if needle not in padded_corpus:
            ungrounded.append(surface)
    return ungrounded


def verify_web_facts(reply: str, actions,
                     user_message: str | None = None,
                     pasted_text_review: bool = False
                     ) -> tuple[str, list[dict]]:
    """Check the reply's numbers and proper names against this
    turn's web evidence. Returns (new_reply, facts) where each fact
    records a rewritten sentence and the tokens it failed on.

    A reply with no successful web_search behind it, or with an
    empty evidence corpus, comes back unchanged — chat turns are
    never rewritten by this check. A pasted-text review turn is
    also unchanged: the pasted text is the source the user asked
    about, so its numbers/names are given, not web claims (Dec 15:
    7 sentences of a spec review were rewritten this way).
    Consecutive rewritten sentences collapse to ONE could-not-
    verify sentence in the reply; facts still records each one.
    """
    if not reply or pasted_text_review:
        return reply, []
    corpus = collect_web_evidence(actions)
    if not corpus:
        return reply, []
    padded_corpus = " " + corpus + " "
    user_norm = _facts_normalize(user_message) if user_message else ""
    user_padded = " " + user_norm + " " if user_norm else ""
    facts: list[dict] = []
    lines = (reply or "").split("\n")
    out_lines: list[str] = []
    for line in lines:
        parts = _FACTS_SENTENCE_SPLIT_RE.split(line)
        new_parts = []
        for sentence in parts:
            if claim_guard.is_refusal(sentence):
                # A refusal belongs to the refusal rescue, not to
                # this check — never rewrite it into a could-not-
                # verify sentence and lose the rescue.
                new_parts.append(sentence)
                continue
            ungrounded = _ungrounded_tokens(sentence, padded_corpus,
                                            user_padded)
            if not ungrounded:
                new_parts.append(sentence)
                continue
            # Dedupe: a run of rewritten sentences shows the
            # could-not-verify wording once, not once per sentence.
            prev = (new_parts[-1] if new_parts
                    else (out_lines[-1] if out_lines else ""))
            if not prev.endswith(COULD_NOT_VERIFY_TEXT):
                new_parts.append(COULD_NOT_VERIFY_TEXT)
            facts.append({"sentence": sentence,
                          "ungrounded": ungrounded,
                          "outcome": "rewritten"})
        out_lines.append(" ".join(new_parts))
    return "\n".join(out_lines), facts


def save_citations(db: Database, run_id: str, conversation_id: str | None,
                   citations: list[dict]) -> None:
    """Persist verified citations so they open after a restart — the
    run registry is in-memory, this table is not."""
    now = now_iso()
    for c in citations or []:
        db.execute(
            "INSERT OR IGNORE INTO citations "
            "(run_id, conversation_id, passage_id, doc_id, title, excerpt, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, conversation_id, c["passage_id"], c["doc_id"],
             c["title"], c["excerpt"], now),
        )


def get_run_citations(db: Database, run_id: str) -> list[dict]:
    """Verified citations saved for one run, in citation order."""
    rows = db.query(
        "SELECT passage_id, doc_id, title, excerpt FROM citations "
        "WHERE run_id = ? ORDER BY id",
        (run_id,),
    )
    return [row_to_dict(r) for r in rows]


def get_citation(db: Database, passage_id_: str) -> dict | None:
    """Resolve one passage ID to its excerpt, from the live store.
    Works after a restart: it re-reads the document file."""
    return documents.resolve_passage(db, passage_id_)


def attach_to_messages(db: Database, conversation_id: str,
                       messages: list[dict]) -> list[dict]:
    """Re-attach saved citations when a chat is reopened.

    A citation attaches only to an assistant message in THIS
    conversation whose own text carries the passage marker — the
    same truth rule as the live path. A message with no marker gets
    nothing; another conversation's citations never leak in. The
    claim is recomputed from the message text, so no extra column
    is needed and it can never disagree with what was said.
    """
    rows = db.query(
        "SELECT passage_id, doc_id, title, excerpt FROM citations "
        "WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    if not rows:
        return messages
    saved = {r["passage_id"]: row_to_dict(r) for r in rows}
    for m in messages:
        if m.get("role") != "assistant":
            continue
        attached = []
        for pid in extract_cited_ids(m.get("content") or ""):
            row = saved.get(pid)
            if row is not None:
                attached.append({**row, "claim": claim_for(
                    m.get("content") or "", pid)})
        if attached:
            m["citations"] = attached
    return messages
