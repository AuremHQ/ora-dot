"""AUTONOMY PACK A4 fixtures 1, 6, 7, 17 + 4/5 regression (RED pehle).

Deploy auto + auth-aware canary (v1.2 §1.6) + circuit breaker.
Flags OFF default — soak (A5) ke baad hi AUTO default hoga.
"""
import json

import pytest
from ora_dot.autonomy_deploy import (
    ALIVE,
    CANARY_INFRA_SUSPECT,
    DEAD,
    PASS,
    REVERT,
    Canary,
    CircuitBreaker,
    DeployConfig,
    DeployLane,
    DeployPlan,
    HttpResponse,
    classify_liveness,
    hard_gate_for,
)

TOKEN = "test-token-not-a-real-secret"


class FakeTransport:
    """path -> HttpResponse ya Exception; headers record (token check)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, path, headers):
        self.calls.append((method, path, dict(headers)))
        result = self.routes[path]
        if isinstance(result, Exception):
            raise result
        return result


def healthy_routes(health_status=200):
    return {
        "/api/health": HttpResponse(health_status, '{"app":"ora-dot"}'),
        "/api/audit": HttpResponse(200, "[]"),
        "/": HttpResponse(200, "<html>ora-dot</html>"),
    }


def make_canary(routes, token=TOKEN):
    transport = FakeTransport(routes)
    canary = Canary(
        transport=transport,
        token_provider=(lambda: token) if token else None,
        smoke_paths=["/api/audit"],
        ui_marker="ora-dot",
    )
    return canary, transport


# --- Fixture 17: health-401 canary -------------------------------------

def test_fixture17_401_without_token_is_alive_zero_revert():
    assert classify_liveness(401, has_token=False) == ALIVE
    assert classify_liveness(200, has_token=True) == ALIVE
    assert classify_liveness(503, has_token=True) == DEAD
    assert classify_liveness(None, has_token=False) == DEAD  # refused/timeout


def test_fixture17_auth_deploy_canary_passes_token_broker_only():
    canary, transport = make_canary(healthy_routes(health_status=200))
    result = canary.run()
    assert result.decision == PASS
    # token sirf Authorization header me gaya, result/digest me plaintext nahi
    assert any(h.get("Authorization") == f"Bearer {TOKEN}"
               for _, _, h in transport.calls)
    assert TOKEN not in json.dumps(result.to_dict())


def test_fixture17_no_token_401_deploy_passes():
    canary, transport = make_canary(healthy_routes(health_status=401), token=None)
    result = canary.run()
    # L1 ALIVE (401 bina token); L2 smoke auth bina fail = one-signal,
    # revert kabhi nahi — yahi 401-contract ka asal point hai.
    assert result.l1 == ALIVE
    assert result.decision != REVERT
    assert all("Authorization" not in h for _, _, h in transport.calls)


def test_fixture17_truly_dead_two_signal_reverts():
    routes = {
        "/api/health": ConnectionRefusedError("refused"),
        "/api/audit": ConnectionRefusedError("refused"),
        "/": ConnectionRefusedError("refused"),
    }
    canary, _ = make_canary(routes)
    result = canary.run()
    assert result.l1 == DEAD and result.l2_ok is False
    assert result.decision == REVERT


def test_fixture17_one_signal_no_revert_infra_suspect():
    # L1 dead, L2 pass -> probe suspect, revert NAHI
    routes = healthy_routes()
    routes["/api/health"] = HttpResponse(503, "bad gateway")
    canary, _ = make_canary(routes)
    result = canary.run()
    assert result.decision == CANARY_INFRA_SUSPECT
    # L1 alive, L2 fail -> bhi one-signal, revert NAHI
    routes = healthy_routes()
    routes["/api/audit"] = HttpResponse(500, "boom")
    canary, _ = make_canary(routes)
    assert canary.run().decision == CANARY_INFRA_SUSPECT


# --- Fixture 1: routine deploy zero taps (flags ON karke, test me) -----

def make_lane(tmp_path, routes, enabled=True):
    canary, _ = make_canary(routes)
    breaker = CircuitBreaker(tmp_path / "breaker.json")
    lane = DeployLane(
        config=DeployConfig(enabled=enabled),
        canary=canary, breaker=breaker,
        state_path=tmp_path / "deploy-state.json",
    )
    return lane, breaker


def test_flags_off_default_deploy_blocked(tmp_path):
    lane, _ = make_lane(tmp_path, healthy_routes(), enabled=False)
    plan = DeployPlan(name="routine-fix", rollback_tag="pre-abc",
                      deploy=lambda: None, revert=lambda: None)
    result = lane.deploy(plan)
    assert result.status == "blocked-flag-off"
    assert DeployConfig().enabled is False
    assert DeployConfig().mode == "SEMI"  # AUTO sirf soak ke baad


def test_fixture1_routine_deploy_canary_pass_zero_taps(tmp_path):
    lane, _ = make_lane(tmp_path, healthy_routes())
    done = []
    plan = DeployPlan(name="routine-fix", rollback_tag="pre-abc",
                      deploy=lambda: done.append("deployed"),
                      revert=lambda: done.append("reverted"))
    result = lane.deploy(plan)
    assert result.status == "deployed"
    assert done == ["deployed"]
    assert any("routine-fix" in line for line in result.digest)


def test_rollback_tag_bina_deploy_banned(tmp_path):
    lane, _ = make_lane(tmp_path, healthy_routes())
    plan = DeployPlan(name="no-tag", rollback_tag="",
                      deploy=lambda: pytest.fail("deploy chala"),
                      revert=lambda: None)
    assert lane.deploy(plan).status == "blocked-no-rollback-tag"


# --- Fixture 6: canary fail -> auto-revert + pause ----------------------

def test_fixture6_confirmed_fail_auto_revert_pause_digest(tmp_path):
    routes = {p: ConnectionRefusedError("down")
              for p in ("/api/health", "/api/audit", "/")}
    lane, breaker = make_lane(tmp_path, routes)
    done = []
    plan = DeployPlan(name="bad-deploy", rollback_tag="pre-abc",
                      deploy=lambda: done.append("deployed"),
                      revert=lambda: done.append("reverted"))
    result = lane.deploy(plan)
    assert result.status == "reverted"
    assert done == ["deployed", "reverted"]
    assert breaker.paused is True or breaker.revert_count_24h() == 1
    assert any("REVERT" in line for line in result.digest)
    assert result.revert_within_deadline is True  # ≤10 min


def test_infra_suspect_pauses_without_revert(tmp_path):
    routes = healthy_routes()
    routes["/api/health"] = HttpResponse(503, "x")
    lane, _ = make_lane(tmp_path, routes)
    done = []
    plan = DeployPlan(name="suspect", rollback_tag="pre-abc",
                      deploy=lambda: done.append("deployed"),
                      revert=lambda: done.append("reverted"))
    result = lane.deploy(plan)
    assert result.status == "paused-canary-infra-suspect"
    assert done == ["deployed"]  # revert NAHI hua


# --- Fixture 7: breaker --------------------------------------------------

def test_fixture7_two_reverts_24h_lane_pause_resume_only_tap(tmp_path):
    breaker = CircuitBreaker(tmp_path / "breaker.json")
    now = 1_000_000.0
    breaker.record_revert(now)
    assert breaker.paused is False
    breaker.record_revert(now + 3600)
    assert breaker.paused is True
    # silent resume banned — bina confirm resume nahi
    assert breaker.resume(confirmed=False) is False
    assert breaker.paused is True
    assert breaker.resume(confirmed=True) is True
    assert breaker.paused is False


def test_breaker_paused_lane_refuses_deploy(tmp_path):
    lane, breaker = make_lane(tmp_path, healthy_routes())
    breaker.record_revert(1000.0)
    breaker.record_revert(2000.0)
    plan = DeployPlan(name="x", rollback_tag="pre-abc",
                      deploy=lambda: pytest.fail("deploy chala"),
                      revert=lambda: None)
    assert lane.deploy(plan).status == "blocked-breaker-paused"


# --- Restart-beech: state resume / clean-abort ---------------------------

def test_restart_mid_deploy_recovers_clean_abort(tmp_path):
    lane, _ = make_lane(tmp_path, healthy_routes())
    state = {"phase": "deploying", "plan": "half", "rollback_tag": "pre-abc"}
    (tmp_path / "deploy-state.json").write_text(json.dumps(state))
    aborted = []
    outcome = lane.recover(abort=lambda s: aborted.append(s["plan"]))
    assert outcome == "clean-abort"
    assert aborted == ["half"]
    assert not (tmp_path / "deploy-state.json").exists()


# --- Fixtures 4/5 regression: money + delete gates -----------------------

def test_fixture4_money_gate_card_halt():
    gate = hard_gate_for("payment")
    assert gate is not None and gate["confirmations_required"] == 1


def test_fixture5_delete_gate_double_confirm_preserved():
    gate = hard_gate_for("delete")
    assert gate is not None and gate["confirmations_required"] == 2
    assert hard_gate_for("routine-fix") is None


def test_deploy_plan_with_money_step_refused(tmp_path):
    lane, _ = make_lane(tmp_path, healthy_routes())
    plan = DeployPlan(name="pay", rollback_tag="pre-abc",
                      deploy=lambda: pytest.fail("deploy chala"),
                      revert=lambda: None, steps=["payment"])
    result = lane.deploy(plan)
    assert result.status == "blocked-hard-gate"
    assert "payment" in result.digest[0]
