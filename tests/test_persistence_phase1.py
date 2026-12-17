"""Phase 1 persistence: write-through artifacts + search honesty (T1-T4).

T1 list output -> store entry AND index entry exist by end of turn.
T2 one store scan fails -> SEARCH_INCOMPLETE naming store+error, never NOT_FOUND.
T3 chit-chat -> nothing auto-saved, no index line.
T4 ambiguous -> save-prompt shown, no silent write.
"""

from ora_dot import notes, persistence
from ora_dot.database import Database

LIST_REPLY = (
    "Phone link list:\n"
    "- dot.auremcto.com kholo\n"
    "- pairing code PC se lo\n"
    "- phone par code dalo\n"
)


def _db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


def test_t1_list_output_writes_store_and_index(tmp_path):
    db = _db(tmp_path)
    result = persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    assert result["status"] == "saved"
    assert result["artifact_type"] == "list"
    # store entry exists and is findable by search, no save command given
    found = notes.search_notes(db, "Phone link list")
    assert found, "artifact must be in the notes store"
    # index entry: topic + date + source conversation + store path
    index = notes.search_notes(db, "artifact-index")
    assert index, "index entry must exist"
    index_note = notes.get_note(db, index[0]["id"])
    assert "conv-1" in index_note["body"]
    assert str(result["note_id"]) in index_note["body"]
    assert result["date"] in index_note["body"]


def test_t1_duplicate_list_not_saved_twice(tmp_path):
    db = _db(tmp_path)
    first = persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    second = persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    assert first["status"] == "saved"
    assert second["status"] == "already_saved"
    assert second["note_id"] == first["note_id"]


def test_t2_failed_store_scan_is_search_incomplete(tmp_path):
    db = _db(tmp_path)

    def broken_store(query):
        raise RuntimeError("notes table locked")

    result = persistence.search_all(
        db, "phone link",
        stores={"notes": broken_store, "documents": lambda q: []},
    )
    assert result["status"] == "SEARCH_INCOMPLETE"
    assert result["status"] != "NOT_FOUND_COMPLETE"
    assert result["failed"][0]["store"] == "notes"
    assert "locked" in result["failed"][0]["error"]
    assert result["reliable"] is False


def test_t2_all_stores_scanned_not_found_is_complete(tmp_path):
    db = _db(tmp_path)
    result = persistence.search_all(db, "kuch-bhi-nahi-hai-xyz")
    assert result["status"] == "NOT_FOUND_COMPLETE"
    assert result["scanned"] == ["notes", "documents", "chats"]
    assert result["reliable"] is True


def test_t2_found_reports_location_and_snippet(tmp_path):
    db = _db(tmp_path)
    persistence.write_through(db, LIST_REPLY, conversation_id="conv-9")
    result = persistence.search_all(db, "pairing code")
    assert result["status"] == "FOUND"
    assert result["matches"][0]["store"] == "notes"
    assert "pairing" in result["matches"][0]["snippet"].lower()


def test_t3_chitchat_nothing_saved(tmp_path):
    db = _db(tmp_path)
    result = persistence.write_through(
        db, "Haan Teji, samajh gaya. Aur batao?", conversation_id="conv-2")
    assert result["status"] == "ephemeral"
    assert notes.list_notes(db) == []


def test_t4_ambiguous_output_prompts_not_silent_write(tmp_path):
    db = _db(tmp_path)
    ambiguous = (
        "Maine socha hai is baare me kaafi der tak aur kuch points hain "
        "jo shayad kaam ke hon, lekin pakka nahi hai ki ye final hai ya "
        "bas ek soch hai jo kal badal bhi sakti hai.\n"
        "- ek point ye hai\n"
        "- dusra point woh hai\n"
    )
    result = persistence.write_through(db, ambiguous, conversation_id="conv-3")
    assert result["status"] == "ambiguous"
    assert result["save_prompt"]
    assert notes.list_notes(db) == [], "ambiguous must not silently write"


def test_classifier_only_six_artifact_types():
    assert persistence.ARTIFACT_TYPES == {
        "list", "plan", "decision", "link-set", "reference", "work-summary"}
    cases = {
        "list": LIST_REPLY,
        "link-set": "Links:\nhttps://a.example.com\nhttps://b.example.com\n",
        "decision": "Decision: Dot PC par hi rahega, VPS par nahi jayega.",
        "plan": "Plan:\nStep 1: pehle ye\nStep 2: phir woh\nStep 3: aakhir me test",
    }
    for expected, text in cases.items():
        got = persistence.classify_output(text)
        assert got["kind"] == "artifact", (expected, got)
        assert got["artifact_type"] == expected, (expected, got)


def test_tools_search_honest_status(tmp_path):
    from ora_dot import tools
    from ora_dot.config import Settings
    db = _db(tmp_path)
    settings = Settings(data_dir=tmp_path)
    empty = tools._search_notes(db, settings, {"query": "phone link"})
    assert empty["search_status"] == "NOT_FOUND_COMPLETE"
    assert empty["scanned"] == ["notes"]
    persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    found = tools._search_notes(db, settings, {"query": "pairing code"})
    assert found["search_status"] == "FOUND"
    assert found["matches"]
