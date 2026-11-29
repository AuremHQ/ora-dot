"""Claim-level citations (P2) — verify, never invent.

The model is shown ONLY the passage IDs the tools returned in this
run. The backend checks every ID the model cites against that allowed
set: a cited ID is verified only when it was actually retrieved AND
still resolves to a real passage in the store. A valid ID is NOT a
correct claim — whether the passage supports the claim is checked by
fixtures and by the user reading the excerpt, never by this module.

Missing evidence is said plainly: "Selected documents mein nahi mila".
The backend never attaches an unrelated citation to an answer.

Verified citations are saved in the database (not the in-memory run
registry), so the UI can still open the excerpt after a restart.
"""

import re

from . import documents
from .audit import now_iso
from .database import Database, row_to_dict

CITATION_RE = re.compile(r"\[(d\d+-p\d+)\]")
URL_RE = re.compile(r"https?://[^\s)\"'<>]+")
MISSING_EVIDENCE_TEXT = "Selected documents mein nahi mila"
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


def verify_citations(db: Database, reply: str, allowed_ids) -> dict:
    """Check the reply's citations against the run's allowed set.

    Returns {"citations": [verified...], "invalid": [ids...]}.
    A verified citation carries its real excerpt from the store.
    An ID is invalid when it was never retrieved in this run, or when
    it no longer resolves (document gone, file unreadable, index out
    of range). Invalid IDs are reported, never silently attached.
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
    if skill_name in DOCUMENT_SKILLS and not allowed_ids \
            and not extract_cited_ids(reply):
        return True
    return False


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
