"""Autonomy unify (Teji 2026-12-18): pack AUTO switch card gate ko
bhi khole, save footer AUTO me na aaye. Hard gates bane rahen."""
import pytest
from ora_dot import gates, persistence, profile

# F-19: pehle yahan sys.modules me stub modules daale jaate the aur
# real modules ke attributes (Database, log_event, get_preference)
# badal diye jaate the, bina restore ke — poori suite zehar. Ab real
# modules hain aur preference sirf is test ke liye monkeypatch hota hai
# (test khatam = apne aap restore).

PREFS = {}


def _get(db, key, default=None):
    return PREFS.get(key, default)


@pytest.fixture(autouse=True)
def _prefs(monkeypatch):
    PREFS.clear()
    monkeypatch.setattr(profile, "get_preference", _get)
    yield
    PREFS.clear()


def test_pack_auto_opens_card_gate():
    PREFS.clear()
    PREFS.update({"autonomy.mode": "AUTO",
                  "autonomy.kill_switch": "false",
                  "autonomy_mode": "ask"})  # purani Dec 3 setting
    assert gates.get_autonomy_mode(None) == "run-everything"
    assert gates.auto_run_allowed(None, "shell", {}) is True
    assert gates.auto_run_allowed(None, "write_file", {}) is True


def test_hard_gates_stay_in_auto():
    PREFS.clear()
    PREFS.update({"autonomy.mode": "AUTO",
                  "autonomy.kill_switch": "false"})
    assert gates.auto_run_allowed(None, "delete_file", {}) is False
    assert gates.auto_run_allowed(None, "save_document", {}) is False
    assert gates.auto_run_allowed(
        None, "github_create_repo", {}) is False
    assert gates.auto_run_allowed(
        None, "browser_fill", {"allow_credentials": True}) is False


def test_kill_switch_closes_gate():
    PREFS.clear()
    PREFS.update({"autonomy.mode": "AUTO",
                  "autonomy.kill_switch": "true",
                  "autonomy_mode": "ask"})
    assert gates.get_autonomy_mode(None) == "ask"
    assert gates.auto_run_allowed(None, "shell", {}) is False


def test_save_footer_suppressed_in_auto_and_after_write():
    reply = "- ek\n- do\n- teen\n- chaar"
    assert persistence.save_offer_for(
        "project bnao", reply, autonomy_auto=True) is None
    assert persistence.save_offer_for(
        "project bnao", reply,
        actions=[{"tool": "write_file"}]) is None
    # AUTO band ho to purana F2 offer waisa hi
    assert persistence.save_offer_for("list do", reply) is not None
