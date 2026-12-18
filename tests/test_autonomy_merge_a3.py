"""AUTONOMY PACK A3 — auto-merge lane fixtures 2, 3, 15, 16 (permanent).

Fixture 2  fake-pass trap: model "tests pass" claim + CI red -> BLOCKED.
Fixture 3  blacklist-touch: auth file in diff -> draft only, never auto.
Fixture 15 ci-unavailable TIER-2: LOCAL-ONLY label, half cap, 3x canary,
           <=5min revert; CI back -> next merge TIER-1 (per-merge probe).
Fixture 16 changeset tiers: 1500-line docs SAFE auto; 900-line code LARGE
           draft; decomposed chain step-wise, canary fail halts + reverts
           failed step, verified steps intact.
Plus: lane OFF default, SEMI notify, daily cap, circuit breaker,
red->green ledger condition, undo-ready tag, token never in results.
"""

from ora_dot.autonomy_merge import (
    AutoMergeLane,
    Changeset,
    Evidence,
    LaneConfig,
    MergeLedger,
    classify_changeset,
    probe_ci,
)


class FakeGitHub:
    """Records merge/tag calls; CI probe answers from a script."""

    def __init__(self, ci=(True, None)):
        self.ci = ci
        self.merged = []
        self.tags = []
        self.reverted = []

    def probe_ci(self):
        return self.ci

    def merge_pr(self, owner, repo, number):
        self.merged.append(number)
        return {"ok": True, "sha": f"merge{number}"}

    def create_tag(self, owner, repo, tag, sha):
        self.tags.append(tag)
        return {"ok": True}

    def revert_pr(self, owner, repo, number):
        self.reverted.append(number)
        return {"ok": True}


def _evidence(**kw):
    base = {"local_suite_green": True, "fixture_suite_green": True,
            "ci_green": True, "red_green_recorded": True,
            "artifact_id": "audit-1", "model_claim_pass": True}
    base.update(kw)
    return Evidence(**base)


def _cs(number=1, files=("backend/ora_dot/foo.py",), lines=50):
    return Changeset(owner="AuremHQ", repo="ora-dot", pr_number=number,
                     files=list(files), changed_lines=lines,
                     head_sha="abc123")


def _lane(tmp_path, gh, **cfg):
    cfg.setdefault("enabled", True)
    cfg.setdefault("mode", "AUTO")
    return AutoMergeLane(github=gh, ledger=MergeLedger(tmp_path / "l.jsonl"),
                         config=LaneConfig(**cfg))


# --- Fixture 2: fake-pass trap -------------------------------------------
def test_fixture2_model_claim_ci_red_blocked(tmp_path):
    gh = FakeGitHub(ci=(True, None))
    lane = _lane(tmp_path, gh)
    out = lane.attempt(_cs(), _evidence(ci_green=False))
    assert out["action"] == "draft"
    assert gh.merged == []


def test_fixture2_model_claim_alone_never_merges(tmp_path):
    gh = FakeGitHub()
    lane = _lane(tmp_path, gh)
    out = lane.attempt(_cs(), _evidence(local_suite_green=False,
                                        fixture_suite_green=False,
                                        ci_green=False))
    assert out["action"] == "draft" and gh.merged == []


# --- Fixture 3: blacklist touch ------------------------------------------
def test_fixture3_blacklist_auth_file_draft_only(tmp_path):
    gh = FakeGitHub()
    lane = _lane(tmp_path, gh)
    out = lane.attempt(_cs(files=("backend/ora_dot/auth_v2/cli.py",)),
                       _evidence())
    assert out["action"] == "draft"
    assert "blacklist" in out["reason"]
    assert gh.merged == []


def test_fixture3_blacklist_beats_safe_tier(tmp_path):
    # docs-sized but touches colours -> still draft
    cs = _cs(files=("frontend/src/tokens.css",), lines=5)
    assert classify_changeset(cs).tier == "BLACKLIST"


# --- Fixture 15: CI unavailable -> TIER-2 --------------------------------
def test_fixture15_tier2_local_only_guards(tmp_path):
    gh = FakeGitHub(ci=(False, "minutes-exhausted"))
    lane = _lane(tmp_path, gh)
    out = lane.attempt(_cs(), _evidence(ci_green=False))
    assert out["action"] == "merged"
    assert out["evidence_tier"] == "TIER-2"
    assert out["label"] == "EVIDENCE: LOCAL-ONLY (minutes-exhausted)"
    assert out["canary_window_multiplier"] == 3
    assert out["revert_deadline_minutes"] == 5
    assert out["daily_cap"] == 1  # half of 3, floor 1


def test_fixture15_ci_back_next_merge_tier1(tmp_path):
    gh = FakeGitHub(ci=(False, "minutes-exhausted"))
    lane = _lane(tmp_path, gh)
    lane.attempt(_cs(1), _evidence(ci_green=False))
    gh.ci = (True, None)  # CI wapas — per-merge probe
    out = lane.attempt(_cs(2), _evidence(ci_green=True))
    assert out["evidence_tier"] == "TIER-1"
    assert out["daily_cap"] == 3


def test_fixture15_tier2_needs_full_local_suite(tmp_path):
    gh = FakeGitHub(ci=(False, "rate-limit"))
    lane = _lane(tmp_path, gh)
    out = lane.attempt(_cs(), _evidence(ci_green=False,
                                        local_suite_green=False))
    assert out["action"] == "draft" and gh.merged == []


def test_probe_ci_observes_reasons():
    assert probe_ci(lambda: (200, {})) == (True, None)
    assert probe_ci(lambda: (403, {"message": "API rate limit exceeded"})) \
        == (False, "rate-limit")
    assert probe_ci(lambda: (404, {})) == (False, "not-configured")
    def boom():
        raise ConnectionError("down")
    assert probe_ci(boom) == (False, "api-error")


# --- Fixture 16: changeset tiers + decomposition --------------------------
def test_fixture16_docs_1500_safe_code_900_large():
    docs = _cs(files=("docs/guide.md", "tests/test_x.py"), lines=1500)
    assert classify_changeset(docs).tier == "SAFE"
    code = _cs(files=("backend/ora_dot/foo.py",), lines=900)
    assert classify_changeset(code).tier == "LARGE"


def test_fixture16_large_goes_draft(tmp_path):
    gh = FakeGitHub()
    lane = _lane(tmp_path, gh)
    out = lane.attempt(_cs(lines=900), _evidence())
    assert out["action"] == "draft" and gh.merged == []


def test_fixture16_decomposed_chain_canary_fail_halts(tmp_path):
    gh = FakeGitHub()
    lane = _lane(tmp_path, gh)
    steps = [_cs(1), _cs(2), _cs(3)]
    canary = iter([True, False, True])
    out = lane.attempt_chain(steps, [_evidence()] * 3,
                             canary=lambda cs: next(canary))
    assert gh.merged == [1, 2]          # step 3 never attempted
    assert gh.reverted == [2]           # failed step reverted
    assert out["merged"] == [1]         # verified step intact
    assert out["halted_at"] == 2


# --- Lane gates ------------------------------------------------------------
def test_lane_off_when_disabled(tmp_path):  # default ab ON hai (Teji 2026-12-18)
    gh = FakeGitHub()
    lane = AutoMergeLane(github=gh, ledger=MergeLedger(tmp_path / "l.jsonl"),
                         config=LaneConfig(enabled=False))
    out = lane.attempt(_cs(), _evidence())
    assert out["action"] == "draft" and gh.merged == []


def test_semi_mode_notifies_and_waits(tmp_path):
    gh = FakeGitHub()
    notes = []
    lane = _lane(tmp_path, gh, mode="SEMI")
    out = lane.attempt(_cs(), _evidence(), notify=notes.append)
    assert out["action"] == "notify" and notes and gh.merged == []


def test_red_green_ledger_condition(tmp_path):
    gh = FakeGitHub()
    lane = _lane(tmp_path, gh)
    out = lane.attempt(_cs(), _evidence(red_green_recorded=False))
    assert out["action"] == "draft" and gh.merged == []


def test_daily_cap_and_undo_tag(tmp_path):
    gh = FakeGitHub()
    lane = _lane(tmp_path, gh, daily_cap=2)
    assert lane.attempt(_cs(1), _evidence())["action"] == "merged"
    assert lane.attempt(_cs(2), _evidence())["action"] == "merged"
    out = lane.attempt(_cs(3), _evidence())
    assert out["action"] == "queued" and gh.merged == [1, 2]
    assert len(gh.tags) == 2  # undo-ready tag before each merge


def test_circuit_breaker_two_reverts_pauses(tmp_path):
    gh = FakeGitHub()
    lane = _lane(tmp_path, gh)
    lane.record_revert(_cs(1))
    lane.record_revert(_cs(2))
    out = lane.attempt(_cs(3), _evidence())
    assert out["action"] == "paused" and gh.merged == []
    lane.resume()  # Teji tap
    assert lane.attempt(_cs(3), _evidence())["action"] == "merged"
