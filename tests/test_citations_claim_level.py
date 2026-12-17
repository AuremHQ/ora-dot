"""P2 claim-level citations — the claim travels with its source.

Teji spec (2026-12-16): a sourced answer shows its claims with the
source card under each claim (Bluepeak proposal / "Training: 2
sessions included"); an answer with no source is marked clearly
(dashed, weaker, "No sources") and never looks as certain as a
sourced one. Citations only ever come from documents actually read
in that run — never fabricated.

These tests pin the pieces that were missing on main: the verified
citation carried no claim text, source cards grouped at the bottom
with the excerpt hidden behind a click, the "Sourced" flag showed
no document count, the .uncited class had no style at all, and a
reopened chat lost its citations entirely.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import citations, documents
from ora_dot.config import Settings
from ora_dot.database import Database

ROOT = Path(__file__).resolve().parents[1]

BLUEPEAK = "Bluepeak proposal. Training: 2 sessions included."
NORTHLINE = "Northline proposal. Training: 0 included, $1,200/day."


def _seed(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    documents.create_document(db, settings, "Bluepeak proposal", BLUEPEAK)
    documents.create_document(db, settings, "Northline proposal", NORTHLINE)
    return db


def _reply(db):
    blue = documents.get_passages(db, 1)[0]["passage_id"]
    north = documents.get_passages(db, 2)[0]["passage_id"]
    reply = (
        f"Bluepeak includes 2 training sessions [{blue}]. "
        f"Northline includes none and charges $1,200/day [{north}]."
    )
    return reply, {blue, north}


def test_verified_citation_carries_its_claim(tmp_path):
    db = _seed(tmp_path)
    reply, allowed = _reply(db)
    checked = citations.verify_citations(db, reply, allowed)
    assert checked["invalid"] == []
    by_title = {c["title"]: c for c in checked["citations"]}
    assert by_title["Bluepeak proposal"]["claim"] == (
        "Bluepeak includes 2 training sessions.")
    assert by_title["Northline proposal"]["claim"] == (
        "Northline includes none and charges $1,200/day.")
    # The excerpt is the real passage text, not the claim restated.
    assert "2 sessions included" in by_title["Bluepeak proposal"]["excerpt"]
    assert "0 included" in by_title["Northline proposal"]["excerpt"]


def test_invented_citation_gets_no_claim_and_no_card(tmp_path):
    db = _seed(tmp_path)
    reply = "Bluepeak includes 5 training sessions [d99-p0]."
    checked = citations.verify_citations(db, reply, set())
    assert checked["citations"] == []
    assert checked["invalid"] == ["d99-p0"]


def test_citations_reattach_to_message_on_reload(tmp_path):
    db = _seed(tmp_path)
    reply, allowed = _reply(db)
    checked = citations.verify_citations(db, reply, allowed)
    citations.save_citations(db, "run-1", "conv-1", checked["citations"])
    messages = [
        {"id": 1, "role": "user", "content": "Training compare karo"},
        {"id": 2, "role": "assistant", "content": reply},
        {"id": 3, "role": "assistant", "content": "Theek hai, aur kuch?"},
    ]
    out = citations.attach_to_messages(db, "conv-1", messages)
    assert [c["title"] for c in out[1]["citations"]] == [
        "Bluepeak proposal", "Northline proposal"]
    assert out[1]["citations"][0]["claim"] == (
        "Bluepeak includes 2 training sessions.")
    # No marker in the message -> no citation invented for it.
    assert not out[2].get("citations")
    assert not out[0].get("citations")


def test_other_conversation_citations_never_attach(tmp_path):
    db = _seed(tmp_path)
    reply, allowed = _reply(db)
    checked = citations.verify_citations(db, reply, allowed)
    citations.save_citations(db, "run-1", "conv-1", checked["citations"])
    messages = [{"id": 9, "role": "assistant", "content": reply}]
    out = citations.attach_to_messages(db, "conv-2", messages)
    assert not out[0].get("citations")


def test_frontend_marks_unsourced_and_counts_documents():
    app = (ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/styles.css").read_text(encoding="utf-8")
    # Sourced flag names how many documents back the answer.
    assert "document" in app and "Sourced —" in app
    # Unsourced answers are labelled, not just un-flagged.
    assert "No sources" in app
    # The uncited style actually exists: plain paper (no border
    # card), weaker opacity — the label carries the meaning.
    assert ".answer.uncited" in css
    uncited = css.split(".answer.uncited", 1)[1].split("}", 1)[0]
    assert "border-left: 0" in uncited
    assert "opacity" in uncited
    # The claim renders with its source card.
    assert "c.claim" in app
