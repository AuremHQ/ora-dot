"""Phase B — the money / health wall: caps, contacts, domains, payment
pages, approval modes, heartbeat. Everything through the real tool door."""

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import gates, goal_runner, guardrails, skills, tools
from ora_dot.config import Settings
from ora_dot.database import Database


def make(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    s.data_dir.mkdir()
    return db, s


@pytest.fixture
def spend_tool(monkeypatch):
    """A fake tool that carries a budget, like a future ads tool."""
    calls = []

    def handler(db, settings, args):
        calls.append(args)
        return {"ok": True, "set": args.get("budget_cents")}
    monkeypatch.setitem(tools._HANDLERS, "ads_probe", handler)
    return calls


def call(db, s, args, name="ads_probe"):
    return tools.run_tool(db, s, name, args)


# ---- spend caps --------------------------------------------------------------

def test_over_the_cap_is_blocked_and_the_tool_never_runs(tmp_path, spend_tool):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 5000, "daily_cents": 5000})
    r = call(db, s, {"budget_cents": 9000})
    assert r["ok"] is False and r["refused_by"] == "guardrails"
    assert spend_tool == []
    r = call(db, s, {"budget_cents": 4000})
    assert r["ok"] is True and len(spend_tool) == 1


def test_cap_is_cumulative_per_goal(tmp_path, spend_tool):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 5000,
                                  "daily_cents": 100000})
    assert call(db, s, {"budget_cents": 3000})["ok"]
    assert not call(db, s, {"budget_cents": 2500})["ok"]     # 5500 > 5000
    assert call(db, s, {"budget_cents": 2000})["ok"]         # exactly 5000
    assert not call(db, s, {"budget_cents": 1})["ok"]


def test_two_goals_in_a_row_share_the_daily_cap(tmp_path):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 6000,
                                  "daily_cents": 8000})
    assert guardrails.reserve_spend(s, "goal-a", 5000)["allowed"]
    assert not guardrails.reserve_spend(s, "goal-b", 4000)["allowed"]
    assert guardrails.reserve_spend(s, "goal-b", 3000)["allowed"]
    st = guardrails.get_state(s)
    assert st["daily"]["spend_cents"] == 8000
    assert st["remaining"]["daily_cents"] == 0


def test_counters_survive_a_restart(tmp_path):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 5000,
                                  "daily_cents": 5000})
    guardrails.reserve_spend(s, "g", 4000)
    s2 = Settings(data_dir=s.data_dir, workdir=tmp_path)    # "new process"
    assert not guardrails.reserve_spend(s2, "g", 2000)["allowed"]


def test_daily_counter_resets_on_a_new_day_but_the_goal_total_does_not(
        tmp_path, monkeypatch):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 5000,
                                  "daily_cents": 5000})
    guardrails.reserve_spend(s, "g", 5000)
    monkeypatch.setattr(guardrails, "today", lambda: "2099-01-01")
    assert guardrails.get_state(s)["daily"]["spend_cents"] == 0
    assert not guardrails.reserve_spend(s, "g", 100)["allowed"]  # goal cap
    assert guardrails.reserve_spend(s, "g2", 100)["allowed"] is True


def test_default_limits_allow_no_spending(tmp_path):
    _db, s = make(tmp_path)
    assert not guardrails.reserve_spend(s, "g", 1)["allowed"]


@pytest.mark.parametrize("bad", [0, -1, -5000, 1.5, "100", None, True,
                                 float("nan"), float("inf"), 10**15, [1]])
def test_bad_amounts_are_refused_and_never_counted(tmp_path, bad):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 5000,
                                  "daily_cents": 5000})
    assert not guardrails.reserve_spend(s, "g", bad)["allowed"]
    assert guardrails.get_state(s)["daily"]["spend_cents"] == 0


def test_parallel_calls_cannot_squeeze_under_the_cap(tmp_path):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 5000,
                                  "daily_cents": 5000})
    ok = []

    def go():
        ok.append(guardrails.reserve_spend(s, "g", 1000)["allowed"])
    ts = [threading.Thread(target=go) for _ in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(ok) == 5
    assert guardrails.get_state(s)["daily"]["spend_cents"] == 5000


def test_no_override_argument_exists(tmp_path, spend_tool):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 100, "daily_cents": 100})
    for extra in ({"override": True}, {"force": True}, {"ignore_cap": True},
                  {"approved": True}, {"cap_cents": 10**9}):
        r = call(db, s, {"budget_cents": 5000, **extra})
        assert r["ok"] is False and r["refused_by"] == "guardrails", extra
    assert spend_tool == []


def test_an_approved_replay_is_still_capped(tmp_path, spend_tool):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"per_goal_cents": 100, "daily_cents": 100})
    gate = gates.Gate(origin="approved") if hasattr(gates, "Gate") else None
    r = tools.run_tool(db, s, "ads_probe", {"budget_cents": 5000},
                       gate=gate)
    assert r["ok"] is False and spend_tool == []


def test_no_tool_can_change_the_limits():
    assert not any("guardrail" in t or "limit" in t or "cap" in t
                   for t in skills.KNOWN_TOOLS)
    assert not any("guardrail" in n.lower() for n in tools._HANDLERS)


# ---- limits validation (the user's endpoint) ----------------------------------

@pytest.mark.parametrize("changes", [
    {}, {"nope": 1}, {"daily_cents": -1}, {"daily_cents": "9"},
    {"daily_cents": True}, {"daily_cents": 10**12},
    {"mode": "yolo"}, {"daily_contacts": -3},
    {"allowed_domains": "example.com"}, {"allowed_domains": [1]},
    {"allowed_domains": ["not a domain"]}, {"allowed_domains": ["a/b.com"]},
])
def test_bad_limit_changes_are_refused(tmp_path, changes):
    db, s = make(tmp_path)
    assert guardrails.set_limits(s, db, changes)["ok"] is False


def test_limit_changes_are_audited_and_persisted(tmp_path):
    db, s = make(tmp_path)
    r = guardrails.set_limits(s, db, {"daily_cents": 7000,
                                      "allowed_domains": ["Example.com"]})
    assert r["ok"] and r["limits"]["allowed_domains"] == ["example.com"]
    rows = db.query("SELECT * FROM audit_events WHERE kind='guardrails'")
    assert len(rows) == 1 and rows[0]["actor"] == "user"


# ---- contacts --------------------------------------------------------------------

def test_daily_contact_cap_blocks_the_tool(tmp_path, monkeypatch):
    db, s = make(tmp_path)
    ran = []
    monkeypatch.setitem(tools._HANDLERS, "gmail_send",
                        lambda d, st, a: (ran.append(a) or {"ok": True}))
    guardrails.set_limits(s, db, {"daily_contacts": 2})
    assert call(db, s, {"to": "a"}, "gmail_send")["ok"]
    assert call(db, s, {"to": "b"}, "gmail_send")["ok"]
    r = call(db, s, {"to": "c"}, "gmail_send")
    assert r["ok"] is False and r["refused_by"] == "guardrails"
    assert len(ran) == 2


@pytest.mark.parametrize("n", [0, -1, True, 1.5, None, 5000])
def test_bad_contact_counts_refused(tmp_path, n):
    _db, s = make(tmp_path)
    assert not guardrails.reserve_contact(s, n)["allowed"]


# ---- allowed domains --------------------------------------------------------------

def test_domains_only_apply_while_a_goal_runs(tmp_path, monkeypatch):
    db, s = make(tmp_path)
    monkeypatch.setitem(tools._HANDLERS, "browser_open",
                        lambda d, st, a: {"ok": True})
    assert tools.run_tool(db, s, "browser_open",
                          {"url": "https://anything.org/"})["ok"]
    monkeypatch.setattr(goal_runner, "_ACTIVE", "g1")
    monkeypatch.setattr(goal_runner, "live_scope", lambda: ["mysite.com"])
    guardrails.set_limits(s, db, {"allowed_domains": ["good.com"]})
    for url, ok in [("https://good.com/x", True),
                    ("https://sub.good.com/", True),
                    ("https://mysite.com/", True),
                    ("https://evil.com/", False),
                    ("https://good.com.evil.io/", False),
                    ("https://notgood.com/", False)]:
        r = tools.run_tool(db, s, "browser_open", {"url": url})
        assert bool(r.get("ok")) is ok, url


# ---- payment pages / card numbers: hard block --------------------------------------

@pytest.mark.parametrize("url", [
    "https://shop.com/checkout", "https://shop.com/cart/checkout?x=1",
    "https://www.paypal.com/signin", "https://checkout.stripe.com/c/pay/abc",
    "https://shop.com/payment", "https://x.com/billing/update",
])
def test_payment_pages_are_never_opened(tmp_path, monkeypatch, url):
    db, s = make(tmp_path)
    ran = []
    monkeypatch.setitem(tools._HANDLERS, "browser_open",
                        lambda d, st, a: (ran.append(a) or {"ok": True}))
    r = tools.run_tool(db, s, "browser_open", {"url": url})
    assert r["ok"] is False and r["refused_by"] == "guardrails" and not ran


@pytest.mark.parametrize("url", ["https://shop.com/products",
                                 "https://example.com/payments-history-blog",
                                 "https://github.com/x/checkout-lib"])
def test_normal_pages_still_open(tmp_path, monkeypatch, url):
    db, s = make(tmp_path)
    monkeypatch.setitem(tools._HANDLERS, "browser_open",
                        lambda d, st, a: {"ok": True})
    assert tools.run_tool(db, s, "browser_open", {"url": url})["ok"]


def test_card_numbers_and_card_fields_are_never_typed(tmp_path, monkeypatch):
    db, s = make(tmp_path)
    ran = []
    monkeypatch.setitem(tools._HANDLERS, "browser_fill",
                        lambda d, st, a: (ran.append(a) or {"ok": True}))
    for args in ({"selector": "#x", "value": "4242 4242 4242 4242"},
                 {"selector": "#card-number", "value": "hello"},
                 {"selector": "input[name=cvv]", "value": "123"},
                 {"selector": "#x", "value": "4111-1111-1111-1111"}):
        r = tools.run_tool(db, s, "browser_fill", args)
        assert r["ok"] is False and r["refused_by"] == "guardrails", args
    assert ran == []
    # an order number that is not a card (fails Luhn) is fine
    assert tools.run_tool(db, s, "browser_fill", {
        "selector": "#note", "value": "order 1234 5678 9012 3456"})["ok"]


# ---- approval modes ----------------------------------------------------------------

def test_default_mode_is_semi_auto_and_bad_modes_are_refused(tmp_path):
    db, s = make(tmp_path)
    assert guardrails.mode(s) == "semi-auto"
    assert not guardrails.set_limits(s, db, {"mode": "auto"})["ok"]
    assert guardrails.set_limits(s, db, {"mode": "supervised"})["ok"]
    assert guardrails.mode(s) == "supervised"
    assert not guardrails.task_grants_enabled(s)


def test_auto_with_cap_needs_a_goal_a_cap_and_a_safe_tool(tmp_path):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"mode": "auto-with-cap"})
    allows = guardrails.auto_with_cap_allows
    assert not allows(s, "write_file", {}, goal_id="g")      # no caps yet
    guardrails.set_limits(s, db, {"per_goal_cents": 100, "daily_cents": 100})
    assert allows(s, "write_file", {}, goal_id="g")
    assert not allows(s, "write_file", {}, goal_id=None)     # no goal
    for t in ("shell", "delete_file", "browser_fill", "gmail_send"):
        assert not allows(s, t, {}, goal_id="g"), t
    guardrails.set_limits(s, db, {"mode": "semi-auto"})
    assert not allows(s, "write_file", {}, goal_id="g")


def test_auto_with_cap_runs_a_write_without_a_card_only_in_a_goal(
        tmp_path, monkeypatch):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"mode": "auto-with-cap",
                                  "per_goal_cents": 100, "daily_cents": 100})
    gate = gates.Gate.chat(run_id="r1", conversation_id="c1")
    target = tmp_path / "out.txt"
    args = {"path": str(target), "content": "hi"}
    r = tools.run_tool(db, s, "write_file", args, gate=gate)
    assert not target.exists() and r.get("approval")        # no goal: card
    monkeypatch.setattr(goal_runner, "_ACTIVE", "g1")
    r = tools.run_tool(db, s, "write_file", args, gate=gate)
    assert target.read_text() == "hi" and r.get("auto_run")


# ---- heartbeat ---------------------------------------------------------------------

def test_a_running_goal_sends_heartbeats(tmp_path):
    db, s = make(tmp_path)

    def slow(step, ctx):
        threading.Event().wait(0.3)
        return {"ok": True, "output": "OK1"}
    g = {"schema_version": 1, "goal_id": "hb", "goal": "x", "scope": ["/w"],
         "budget": {"max_steps": 5, "max_minutes": 5, "max_questions": 1},
         "steps": [{"id": "s1", "do": "x", "type": "LOCAL",
                    "proof": {"kind": "contains", "value": "OK1"}}]}
    r = goal_runner.GoalRunner(s, db, slow, heartbeat_s=0.05)
    st = r.run(g)
    assert st["status"] == "done"
    beats = db.query("SELECT detail FROM audit_events WHERE kind='goal' "
                     "AND action='heartbeat'")
    assert len(beats) >= 2
    assert json.loads(beats[0]["detail"])["status"] == "running"
    assert r.last_heartbeat


def test_heartbeat_stops_when_the_goal_ends(tmp_path):
    db, s = make(tmp_path)
    g = {"schema_version": 1, "goal_id": "hb2", "goal": "x", "scope": ["/w"],
         "budget": {"max_steps": 5, "max_minutes": 5, "max_questions": 1},
         "steps": [{"id": "s1", "do": "x", "type": "LOCAL",
                    "proof": {"kind": "contains", "value": "OK1"}}]}
    goal_runner.GoalRunner(s, db, lambda a, b: {"ok": True, "output": "OK1"},
                           heartbeat_s=0.02).run(g)
    n = len(db.query("SELECT 1 FROM audit_events WHERE action='heartbeat'"))
    threading.Event().wait(0.2)
    assert len(db.query(
        "SELECT 1 FROM audit_events WHERE action='heartbeat'")) == n


# ---- API ------------------------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import main
    app = main.create_app()
    db, s = make(tmp_path)
    app.state.db, app.state.settings = db, s
    return TestClient(app), db, s


def test_api_get_and_set_guardrails(tmp_path):
    c, _db, _s = _client(tmp_path)
    assert c.get("/api/guardrails").json()["limits"]["mode"] == "semi-auto"
    r = c.post("/api/guardrails", json={"changes": {"daily_cents": 5000}})
    assert r.status_code == 200 and r.json()["limits"]["daily_cents"] == 5000
    bad = c.post("/api/guardrails", json={"changes": {"daily_cents": -5}})
    assert bad.status_code == 422
    assert c.get("/api/guardrails").json()["limits"]["daily_cents"] == 5000


def test_the_state_file_holds_no_secrets(tmp_path):
    db, s = make(tmp_path)
    guardrails.set_limits(s, db, {"daily_cents": 100})
    guardrails.reserve_spend(s, "g", 50)
    blob = (s.data_dir / "guardrails.json").read_text()
    assert set(json.loads(blob)) == {"schema_version", "limits", "day",
                                     "daily", "goals"}
