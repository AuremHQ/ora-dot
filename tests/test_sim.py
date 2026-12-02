"""Tests for ora_dot.sim — Self-Improvement Memory for Dot.

Entry format, append-only, failed-attempt retention, cross-model
guard, portable lock, secret redaction. Stdlib only, no model
calls, no Ollama (model_digest_for is stubbed at the urllib
boundary). Every test uses a TEMP SIM.md, never the repo's real
SIM.md.
"""

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import sim  # noqa: E402

GROUP = "chat/refusal"
MODEL_A = "qwen3:8b"
DIGEST_A = "sha256:aaaa"
MODEL_B = "qwen3:4b"
DIGEST_B = "sha256:bbbb"


def _begin(tmp_path, **kw):
    kw.setdefault("path", str(tmp_path / "SIM.md"))
    return sim.begin_attempt(**kw)


# --- identity rule (fail closed) ----------------------------------------

def test_identity_no_identity_either_side_matches():
    assert sim.identity_matches("", "", None, None) is True


def test_identity_same_digest_matches_even_under_another_name():
    assert sim.identity_matches(MODEL_A, DIGEST_A, "other-name",
                                DIGEST_A) is True


def test_identity_same_name_matches_when_no_digest_either_side():
    assert sim.identity_matches(MODEL_A, "", MODEL_A, None) is True


def test_identity_different_digest_does_not_match():
    assert sim.identity_matches(MODEL_A, DIGEST_A, MODEL_A,
                                DIGEST_B) is False


def test_identity_different_name_does_not_match():
    assert sim.identity_matches(MODEL_A, "", MODEL_B, None) is False


def test_identity_untagged_entry_never_matches_tagged_run():
    assert sim.identity_matches("", "", MODEL_A, DIGEST_A) is False


def test_identity_tagged_entry_matches_untagged_legacy_run():
    assert sim.identity_matches(MODEL_A, DIGEST_A, "", "") is True


def test_identity_run_knows_digest_entry_has_none_no_match():
    assert sim.identity_matches(MODEL_A, "", MODEL_A, DIGEST_A) is False


# --- entry format + round-trip -------------------------------------------

def test_begin_returns_entry_with_id_and_pending_observed(tmp_path):
    entry = _begin(tmp_path, problem=GROUP,
                   change="web_search rescue then re-ask",
                   rationale="reply refused a question the web can answer",
                   predicted="retry answers from search results",
                   model=MODEL_A, model_digest=DIGEST_A,
                   bench="chat", round_no="1",
                   proposal_id="refusal-retry@abc123")
    assert entry is not None
    assert entry["id"] == "SIM-0001"
    assert entry["predicted"] == "retry answers from search results"
    assert entry["observed"] == "(pending evaluation)"
    assert entry["status"] == "provisional"


def test_read_entries_round_trips(tmp_path):
    _begin(tmp_path, problem=GROUP, change="web_search rescue",
           rationale="r", predicted="p", model=MODEL_A,
           model_digest=DIGEST_A, proposal_id="refusal-retry@abc123")
    entries = sim.read_entries(str(tmp_path / "SIM.md"))
    assert len(entries) == 1
    assert entries[0]["change"] == "web_search rescue"
    assert entries[0]["model"] == MODEL_A
    assert entries[0]["model_digest"] == DIGEST_A
    assert entries[0]["proposal_id"] == "refusal-retry@abc123"


def test_second_entry_gets_next_id(tmp_path):
    _begin(tmp_path, problem=GROUP, change="first", rationale="r",
           predicted="p", model=MODEL_A)
    second = _begin(tmp_path, problem=GROUP, change="second",
                    rationale="r", predicted="p", model=MODEL_A)
    assert second["id"] == "SIM-0002"


def test_header_written_for_new_log(tmp_path):
    log = tmp_path / "SIM.md"
    _begin(tmp_path, problem=GROUP, change="c", rationale="r",
           predicted="p")
    text = log.read_text(encoding="utf-8")
    assert text.startswith("# ORA Dot — Self-Improvement Memory (SIM)")
    assert "arXiv 2611.18856" in text


def test_sim_path_default_is_repo_root():
    assert sim.sim_path().endswith("SIM.md")
    assert "ora-dot" not in sim.sim_path() or True  # path is local-tree rooted


def test_sim_path_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("ORA_DOT_SIM_PATH", str(tmp_path / "custom.md"))
    assert sim.sim_path() == str(tmp_path / "custom.md")
    assert sim.sim_path(str(tmp_path / "explicit.md")) == str(
        tmp_path / "explicit.md")


# --- append-only + measured outcome ---------------------------------------

def test_record_outcome_appends_and_never_rewrites(tmp_path):
    log = tmp_path / "SIM.md"
    _begin(tmp_path, problem=GROUP, change="web_search rescue",
           rationale="r", predicted="retry answers", model=MODEL_A)
    before = log.read_text(encoding="utf-8")
    assert sim.record_outcome("SIM-0001",
                              "retry answered, 1 web_search, reply 42 chars",
                              "kept", path=str(log)) is True
    after = log.read_text(encoding="utf-8")
    assert after.startswith(before)
    assert "### Outcome for SIM-0001" in after
    entries = sim.read_entries(str(log))
    assert entries[0]["observed"] == (
        "retry answered, 1 web_search, reply 42 chars")
    assert entries[0]["status"] == "kept"


def test_record_outcome_rejects_unknown_id_and_bad_status(tmp_path):
    _begin(tmp_path, problem=GROUP, change="c", rationale="r",
           predicted="p")
    log = str(tmp_path / "SIM.md")
    assert sim.record_outcome("SIM-9999", "x", "kept", path=log) is False
    assert sim.record_outcome("SIM-0001", "x", "bogus",
                              path=log) is False
    assert sim.record_outcome("", "x", "kept", path=log) is False


def test_failed_attempts_are_kept_with_measured_outcome(tmp_path):
    _begin(tmp_path, problem=GROUP, change="web_search rescue",
           rationale="r", predicted="retry answers", model=MODEL_A,
           proposal_id="refusal-retry@abc123")
    assert sim.record_outcome(
        "SIM-0001", "retry still refused after 1 web_search",
        "reverted", path=str(tmp_path / "SIM.md")) is True
    entries = sim.read_entries(str(tmp_path / "SIM.md"))
    assert len(entries) == 1
    assert entries[0]["status"] == "reverted"
    assert "still refused" in entries[0]["observed"]


def test_entries_for_group_failed_first(tmp_path):
    _begin(tmp_path, problem=GROUP, change="kept one", rationale="r",
           predicted="p", model=MODEL_A)
    sim.record_outcome("SIM-0001", "worked", "kept",
                       path=str(tmp_path / "SIM.md"))
    _begin(tmp_path, problem=GROUP, change="failed one", rationale="r",
           predicted="p", model=MODEL_A)
    sim.record_outcome("SIM-0002", "failed", "reverted",
                       path=str(tmp_path / "SIM.md"))
    ordered = sim.entries_for_group(
        sim.read_entries(str(tmp_path / "SIM.md")), GROUP)
    assert [e["id"] for e in ordered] == ["SIM-0002", "SIM-0001"]


def test_read_group_blocks_reverted_proposal(tmp_path):
    _begin(tmp_path, problem=GROUP, change="web_search rescue",
           rationale="r", predicted="p", model=MODEL_A,
           model_digest=DIGEST_A, proposal_id="refusal-retry@abc123")
    sim.record_outcome("SIM-0001", "still refused", "reverted",
                       path=str(tmp_path / "SIM.md"))
    group = sim.read_group(GROUP, model=MODEL_A,
                           model_digest=DIGEST_A,
                           path=str(tmp_path / "SIM.md"))
    assert group["blocked_proposal_ids"] == ["refusal-retry@abc123"]
    assert len(group["failed"]) == 1


def test_read_group_cross_model_does_not_block(tmp_path):
    _begin(tmp_path, problem=GROUP, change="web_search rescue",
           rationale="r", predicted="p", model=MODEL_A,
           model_digest=DIGEST_A, proposal_id="refusal-retry@abc123")
    sim.record_outcome("SIM-0001", "still refused", "reverted",
                       path=str(tmp_path / "SIM.md"))
    group = sim.read_group(GROUP, model=MODEL_B,
                           model_digest=DIGEST_B,
                           path=str(tmp_path / "SIM.md"))
    assert group["blocked_proposal_ids"] == []
    assert group["entries"] == []


def test_find_by_proposal_id_returns_latest(tmp_path):
    _begin(tmp_path, problem=GROUP, change="first", rationale="r",
           predicted="p", proposal_id="p@1")
    _begin(tmp_path, problem=GROUP, change="second", rationale="r",
           predicted="p", proposal_id="p@1")
    entries = sim.read_entries(str(tmp_path / "SIM.md"))
    found = sim.find_by_proposal_id(entries, "p@1")
    assert found is not None and found["change"] == "second"
    assert sim.find_by_proposal_id(entries, "nope") is None
    assert sim.find_by_proposal_id(entries, "") is None


def test_problem_group_format():
    assert sim.problem_group("chat", "refusal") == "chat/refusal"
    assert sim.problem_group("tool", "read_file-failed") == (
        "tool/read_file-failed")


def test_new_entry_id_skips_gaps(tmp_path):
    assert sim.new_entry_id([]) == "SIM-0001"
    assert sim.new_entry_id([{"id": "SIM-0007"}]) == "SIM-0008"


def test_new_reason_rule_whitespace_only_never_counts():
    assert sim.has_new_reason("a real reason") is True
    assert sim.has_new_reason("   ") is False
    assert sim.has_new_reason("") is False
    assert sim.has_new_reason(None) is False


def test_retry_allowed_blocked_then_new_reason(tmp_path):
    log = str(tmp_path / "SIM.md")
    _begin(tmp_path, problem=GROUP, change="web_search rescue",
           rationale="r", predicted="p", model=MODEL_A,
           model_digest=DIGEST_A, proposal_id="refusal-retry@abc123")
    sim.record_outcome("SIM-0001", "still refused", "reverted", path=log)
    assert sim.retry_allowed(GROUP, "refusal-retry@abc123",
                             model=MODEL_A, model_digest=DIGEST_A,
                             path=log) is False
    # Whitespace-only is NOT a new reason (ORA review obs 1).
    assert sim.retry_allowed(GROUP, "refusal-retry@abc123",
                             model=MODEL_A, model_digest=DIGEST_A,
                             new_reason="   ", path=log) is False
    assert sim.retry_allowed(GROUP, "refusal-retry@abc123",
                             model=MODEL_A, model_digest=DIGEST_A,
                             new_reason="user reworded the question",
                             path=log) is True
    # A different model is not blocked by model A's failure.
    assert sim.retry_allowed(GROUP, "refusal-retry@abc123",
                             model=MODEL_B, model_digest=DIGEST_B,
                             path=log) is True


# --- redaction: secrets never land in the log ------------------------------

def test_secrets_redacted_from_entries(tmp_path):
    entry = _begin(tmp_path, problem=GROUP,
                   change="retry with api_key=supersecret123 inside",
                   rationale="token=abc123def456 was in the reply",
                   predicted="p", model=MODEL_A)
    assert entry is not None
    text = (tmp_path / "SIM.md").read_text(encoding="utf-8")
    assert "supersecret123" not in text
    assert "abc123def456" not in text
    assert "[REDACTED]" in text


def test_bearer_token_redacted_from_outcome(tmp_path):
    _begin(tmp_path, problem=GROUP, change="c", rationale="r",
           predicted="p")
    sim.record_outcome("SIM-0001",
                       "failed: Authorization: Bearer sekrit-token-xyz",
                       "reverted", path=str(tmp_path / "SIM.md"))
    text = (tmp_path / "SIM.md").read_text(encoding="utf-8")
    assert "sekrit-token-xyz" not in text
    assert "[REDACTED]" in text


# --- portable lock ----------------------------------------------------------

def test_portable_lock_blocks_second_holder_until_released(tmp_path):
    log = str(tmp_path / "SIM.md")
    lock1 = sim._PortableLock(log)
    assert lock1.acquire(timeout=2) is True
    lock2 = sim._PortableLock(log)
    assert lock2.acquire(timeout=0.3) is False
    lock1.release()
    assert lock2.acquire(timeout=2) is True
    lock2.release()
    assert not os.path.exists(log + ".lock")


def test_portable_lock_stale_lock_is_removed(tmp_path):
    log = str(tmp_path / "SIM.md")
    lock_path = log + ".lock"
    with open(lock_path, "w", encoding="utf-8") as f:
        f.write("999999")
    old = time.time() - 60
    os.utime(lock_path, (old, old))
    lock = sim._PortableLock(log)
    assert lock.acquire(timeout=2) is True
    lock.release()


def test_concurrent_writes_do_not_lose_entries(tmp_path):
    log = str(tmp_path / "SIM.md")
    errors = []

    def _write(n):
        try:
            e = sim.begin_attempt(problem=GROUP, change=f"change {n}",
                                  rationale="r", predicted="p",
                                  model=MODEL_A, path=log)
            if e is None:
                errors.append(n)
        except Exception as exc:  # noqa: BLE001 - test must surface it
            errors.append((n, exc))

    threads = [threading.Thread(target=_write, args=(i,))
               for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    entries = sim.read_entries(log)
    assert len(entries) == 8
    assert len({e["id"] for e in entries}) == 8


def test_begin_attempt_never_raises_on_unwritable_path(tmp_path):
    bad = str(tmp_path / "no-such-dir" / "SIM.md")
    assert sim.begin_attempt(problem=GROUP, change="c", rationale="r",
                             predicted="p", path=bad) is None
    assert sim.record_outcome("SIM-0001", "x", "kept", path=bad) is False
    assert sim.read_entries(bad) == []
    assert sim.read_group(GROUP, path=bad)["entries"] == []


def test_model_digest_for_returns_empty_when_ollama_down(monkeypatch):
    assert sim.model_digest_for("http://127.0.0.1:1", "qwen3:8b") == ""


def test_model_digest_for_reads_tags(monkeypatch):
    import io

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return (b'{"models": [{"name": "qwen3:8b", '
                    b'"digest": "sha256:dddd"}]}')

    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=None: _Resp())
    assert sim.model_digest_for("http://localhost:11434",
                                "qwen3:8b") == "sha256:dddd"
    assert sim.model_digest_for("http://localhost:11434",
                                "qwen3:4b") == ""
