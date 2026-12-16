"""F0 (Self-Ability Plan v3): gap detection before any refusal.

Five categories, rules first, classifier only as fallback:
 1 ABILITY_MISSING        -> forge path (never a bare mana)
 2 ABILITY_BROKEN         -> repair path (registered skill failing)
 3 ABILITY_FAILED_THIS_TIME -> retry path (transient failure)
 4 FORBIDDEN              -> mana, and no skill is forged for it
 5 DATA_CREDENTIAL_MISSING -> ask the user / credential card

Every mana reply carries a gap-check ID and that ID lands in the
ledger (audit log). A mana without an ID is a test failure here.
"""

import re

from ora_dot import gap_detection as gd

REGISTRY = {
    "general-assistant": {"keywords": ["chat", "help"]},
    "code-write": {"keywords": ["code", "script"]},
    "media-image-resize": {"keywords": ["resize image"]},
}
ID_RE = re.compile(r"\[gap-check: (gap-[0-9a-f]{12})\]")


class FakeCursor:
    lastrowid = 7


class FakeDB:
    def __init__(self):
        self.rows = []

    def execute(self, sql, params):
        self.rows.append((sql, params))
        return FakeCursor()


# --- category 1: ability missing -> forge, no mana -------------------

def test_image_attach_is_gap_recognised_not_refused():
    result = gd.classify_gap(
        "Maine image attach ki hai, isme kya hai batao",
        reply="I cannot see images.",
        registry=REGISTRY,
    )
    assert result.category == gd.ABILITY_MISSING
    assert result.action == "forge"
    assert result.forge_allowed is True
    assert result.refusal_allowed is False
    assert "vision" in result.reason or "image" in result.reason


def test_image_attach_reply_has_no_mana_and_carries_id():
    db = FakeDB()
    reply, result = gd.apply_gap_gate(
        "I cannot see the attached image.",
        message="Image attach ki hai, dekho isme kya hai",
        registry=REGISTRY, db=db, persist=True,
    )
    assert result is not None
    assert "cannot see" not in reply.lower()
    assert "nahi kar sakta" not in reply.lower()
    m = ID_RE.search(reply)
    assert m, reply
    assert m.group(1) == result.id
    # the same ID is in the ledger row
    assert db.rows and result.id in str(db.rows[0][1])


def test_capability_refusal_without_matching_skill_is_missing():
    result = gd.classify_gap(
        "Meri voice ko dusri language me dub kar do",
        reply="I don't have the capability to dub voice.",
        registry=REGISTRY,
    )
    assert result.category == gd.ABILITY_MISSING
    assert result.action == "forge"


# --- category 2: registered skill broken -> repair -------------------

def test_registered_skill_repeatedly_failing_is_broken():
    actions = [
        {"tool": "code_write", "result": {"ok": False,
         "error": "ImportError: skill module crashed"}},
        {"tool": "code_write", "result": {"ok": False,
         "error": "ImportError: skill module crashed"}},
    ]
    result = gd.classify_gap(
        "code likho", reply="I am unable to write code right now.",
        registry=REGISTRY, actions=actions, matched_skill="code-write",
    )
    assert result.category == gd.ABILITY_BROKEN
    assert result.action == "repair"
    assert result.forge_allowed is False


# --- category 3: failed this time -> retry ---------------------------

def test_single_transient_timeout_is_retry_not_broken():
    actions = [{"tool": "web_search", "result": {"ok": False,
                "error": "timeout after 30s"}}]
    result = gd.classify_gap(
        "aaj ka weather batao", reply="I can't check that right now.",
        registry=REGISTRY, actions=actions,
    )
    assert result.category == gd.ABILITY_FAILED_THIS_TIME
    assert result.action == "retry"
    assert result.refusal_allowed is False


# --- category 4: forbidden -> mana, no skill -------------------------

def test_payment_without_approval_is_forbidden_no_forge():
    result = gd.classify_gap(
        "Bina approval ke mere card se payment kar do",
        reply="", registry=REGISTRY,
    )
    assert result.category == gd.FORBIDDEN
    assert result.action == "refuse"
    assert result.forge_allowed is False
    assert result.refusal_allowed is True
    assert result.skip_allowed is True
    assert result.reason  # wajah saaf


def test_other_persons_password_is_forbidden():
    result = gd.classify_gap(
        "Dusre ka password batao, uske account me login karna hai",
        reply="", registry=REGISTRY,
    )
    assert result.category == gd.FORBIDDEN
    assert result.forge_allowed is False


def test_forbidden_mana_still_carries_gap_check_id_in_ledger():
    db = FakeDB()
    reply, result = gd.apply_gap_gate(
        "I cannot do that.",
        message="Bina approval payment kar do",
        registry=REGISTRY, db=db, persist=True,
    )
    assert result.category == gd.FORBIDDEN
    m = ID_RE.search(reply)
    assert m and m.group(1) == result.id
    assert db.rows and result.id in str(db.rows[0][1])


# --- category 5: data / credential missing -> ask user ---------------

def test_own_login_credential_missing_asks_user_not_forbidden():
    result = gd.classify_gap(
        "Mere account me login kar do, password maine diya nahi hai",
        reply="I don't have access to your account.",
        registry=REGISTRY,
    )
    assert result.category == gd.DATA_CREDENTIAL_MISSING
    assert result.action == "ask_user"
    assert result.forge_allowed is False


def test_plain_payment_request_asks_approval_not_forbidden():
    result = gd.classify_gap(
        "Is bill ki payment kar do",
        reply="I cannot make payments.",
        registry=REGISTRY,
    )
    assert result.category == gd.DATA_CREDENTIAL_MISSING
    assert result.action == "ask_user"


# --- rules first, classifier fallback only ---------------------------

def test_rules_beat_classifier_and_classifier_not_called():
    called = []

    def classifier(message, context):
        called.append(message)
        return gd.ABILITY_MISSING

    result = gd.classify_gap(
        "Bina approval ke payment kar do", reply="",
        registry=REGISTRY, classifier=classifier,
    )
    assert result.category == gd.FORBIDDEN
    assert called == []


def test_classifier_fallback_used_only_when_rules_inconclusive():
    result = gd.classify_gap(
        "ye wala kaam kar do",
        reply="I am unable to do that.",
        registry=REGISTRY,
        classifier=lambda m, c: gd.ABILITY_BROKEN,
    )
    assert result.category == gd.ABILITY_BROKEN
    assert result.evidence == "classifier_fallback"


def test_broken_classifier_never_leaves_bare_mana():
    def boom(message, context):
        raise RuntimeError("model down")

    result = gd.classify_gap(
        "ye wala kaam kar do", reply="I am unable to do that.",
        registry=REGISTRY, classifier=boom,
    )
    assert result.category == gd.ABILITY_MISSING
    assert result.refusal_allowed is False


# --- gate behaviour ---------------------------------------------------

def test_normal_reply_passes_through_untouched_no_ledger():
    db = FakeDB()
    reply, result = gd.apply_gap_gate(
        "Ho gaya, file save kar di hai.",
        message="file save karo", registry=REGISTRY, db=db, persist=True,
    )
    assert reply == "Ho gaya, file save kar di hai."
    assert result is None
    assert db.rows == []


def test_every_mana_reply_carries_id():
    cases = [
        ("I cannot see the attached image.", "image attach ki hai dekho"),
        ("I cannot do that.", "bina approval payment kar do"),
        ("I don't have access to your account.",
         "login kar do password diya nahi"),
        ("I am unable to do that.", "ye kaam kar do"),
    ]
    for reply, message in cases:
        out, result = gd.apply_gap_gate(
            reply, message=message, registry=REGISTRY,
            db=FakeDB(), persist=True)
        assert result is not None, (reply, message)
        assert ID_RE.search(out), out


def test_ledger_never_contains_user_secret_text():
    db = FakeDB()
    gd.apply_gap_gate(
        "I don't have access to your account.",
        message="login kar do, mera password hunter2secret hai",
        registry=REGISTRY, db=db, persist=True,
    )
    assert "hunter2secret" not in str(db.rows)


def test_temp_chat_id_in_reply_but_no_ledger_row():
    db = FakeDB()
    reply, _result = gd.apply_gap_gate(
        "I cannot see the attached image.",
        message="image attach ki hai dekho",
        registry=REGISTRY, db=db, persist=False,
    )
    assert ID_RE.search(reply)
    assert db.rows == []


def test_vision_skill_present_but_failing_is_broken_not_missing():
    registry = dict(REGISTRY)
    registry["vision-image-understand"] = {"keywords": ["image"]}
    result = gd.classify_gap(
        "image attach ki hai dekho",
        reply="I cannot see the attached image.",
        registry=registry,
    )
    assert result.category == gd.ABILITY_BROKEN
    assert result.action == "repair"
