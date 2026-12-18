"""G2 live proof 2026-12-17 (job a567789b800bf9ec): do kamzoriyan.

1. State clobber: SentinelFixer file se fresh load karke transition
   (claimed -> waiting, attempts=1, history) likhta hai, phir
   SentinelStore ka agla ingest apni purani in-memory state file par
   overwrite kar deta hai — history gayab, attempts 1->0, claims
   counter peeche. Dusra tick phir attempt1 claim karta hai.
   Store ke har mutating op ko disk se fresh reload karna hai
   (fixer wala .sentinel-state.lock share karke), digest bhi fresh.

2. Producer shape refusal par corrective retry nahi tha: model ne
   regression test_path chuna par content add-edit nahi bheja ->
   parse_proposal refusal seedha job attempt jala deti thi.
   propose() ko EK corrective retry dena hai (exact error + sahi
   shape); dusri baar bhi fail = ProducerError. Model-down/timeout
   par retry NAHI (attempt/time bache).
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sentinel import SentinelStore
from ora_dot.sentinel_producer import ModelProducer, ProducerError

BUG = {"kind": "error", "component": "calc", "title": "calc add wrong",
       "message": "ValueError: add(2,3) gave -1 in calc.py line 2"}
OTHER = {"kind": "error", "component": "mul", "title": "mul wrong",
         "message": "ValueError: mul(2,3) gave 5 in mul.py line 4"}
FP = "a567789b800bf9ec"
REG = f"tests/test_regression_{FP}.py"
JOB = {"job_id": "job-x", "fingerprint": FP, "title": BUG["title"],
       "category": "normal", "event": dict(BUG)}


def _disk(data):
    return json.loads((data / "sentinel-state.json").read_text())


def _fixer_write(data, fp):
    """SentinelFixer jaisa external write: fresh load, transition,
    attempts/history/claims, file par wapas."""
    state = _disk(data)
    rec = state["records"][fp]
    rec["status"] = "waiting"
    rec["attempts"] = 1
    rec["history"] = [
        {"from": "waiting", "to": "claimed", "attempt": 1,
         "reason": "claim", "worker": "w1"},
        {"from": "claimed", "to": "waiting", "attempt": 1,
         "reason": f"new regression {REG!r} needs its add edit",
         "worker": "w1"}]
    state["fix_counters"] = {"claims": 1}
    state["seq"] = int(state.get("seq", 0)) + 5
    (data / "sentinel-state.json").write_text(json.dumps(state))
    return state["seq"]


def _assert_fixer_state_kept(data, fp):
    state = _disk(data)
    rec = state["records"][fp]
    assert rec["attempts"] == 1, rec
    assert len(rec["history"]) == 2, rec
    assert rec["status"] == "waiting"
    assert state["fix_counters"]["claims"] == 1
    return state


def test_ingest_does_not_clobber_fixer_transition(tmp_path):
    data = tmp_path / "data"
    store = SentinelStore(data)
    r = store.ingest(BUG, reproduced=True, confirmation_source="test")
    fp = r["fingerprint"]
    seq = _fixer_write(data, fp)
    # dusra ingest (live proof: 997e38ff count 11->12 wala ingest)
    store.ingest(OTHER, reproduced=True, confirmation_source="test")
    state = _assert_fixer_state_kept(data, fp)
    assert state["seq"] > seq  # seq peeche nahi gaya
    assert state["counters"]["total_events"] == 2
    assert len(state["records"]) == 2


def test_pause_resume_noise_do_not_clobber_fixer_transition(tmp_path):
    data = tmp_path / "data"
    store = SentinelStore(data)
    fp = store.ingest(BUG, reproduced=True,
                      confirmation_source="test")["fingerprint"]
    _fixer_write(data, fp)
    store.pause()
    assert _assert_fixer_state_kept(data, fp)["paused"] is True
    _fixer_write(data, fp)
    store.resume()
    assert _assert_fixer_state_kept(data, fp)["paused"] is False
    _fixer_write(data, fp)
    store.propose_noise("mul wrong", by="sentinel")
    state = _assert_fixer_state_kept(data, fp)
    assert state["noise_proposed"][0]["pattern"] == "mul wrong"
    _fixer_write(data, fp)
    store.approve_noise("mul wrong", by="teji")
    state = _assert_fixer_state_kept(data, fp)
    assert state["noise_approved"][0]["pattern"] == "mul wrong"


def test_digest_reads_fresh_fixer_state(tmp_path):
    data = tmp_path / "data"
    store = SentinelStore(data)
    fp = store.ingest(BUG, reproduced=True,
                      confirmation_source="test")["fingerprint"]
    _fixer_write(data, fp)
    d = store.digest()
    assert d["budget"]["fixes_attempted"] == 1
    assert d["waiting"][0]["attempts"] == 1


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, messages, tools=None, model=None):
        self.calls.append(messages)
        reply = self.replies.pop(0) if self.replies else ""
        if isinstance(reply, Exception):
            raise reply
        return {"role": "assistant", "content": reply}


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "tests" / "test_calc.py").write_text(
        "def test_add():\n    assert True\n")
    return repo


# Live refusal shape: regression test_path, par add-edit gayab —
# sirf code edit bheja.
MISSING_ADD = json.dumps({
    "diagnosis": "add subtracts",
    "test_path": REG,
    "edits": [{"path": "calc.py", "old": "return a - b",
               "new": "return a + b"}]})
VALID = json.dumps({
    "diagnosis": "add subtracts",
    "test_path": REG,
    "edits": [
        {"path": REG,
         "content": "def test_add():\n"
                    "    assert 2 + 3 == 5\n"},
        {"path": "calc.py", "old": "return a - b",
         "new": "return a + b"}]})


def test_propose_corrective_retry_after_missing_add_edit(tmp_path):
    model = FakeModel([MISSING_ADD, VALID])
    proposal = ModelProducer(model).propose(dict(JOB), _repo(tmp_path))
    assert proposal["test_path"] == REG
    assert any(e["path"] == REG and "content" in e
               for e in proposal["patch"]["edits"])
    assert len(model.calls) == 2
    # corrective prompt me exact refusal + sahi shape dono hon
    retry_prompt = "\n".join(m["content"] for m in model.calls[1])
    assert "needs its add edit" in retry_prompt
    assert REG in retry_prompt
    assert '"content"' in retry_prompt


def test_propose_two_invalid_replies_error_two_calls(tmp_path):
    model = FakeModel([MISSING_ADD, MISSING_ADD])
    with pytest.raises(ProducerError, match="needs its add edit"):
        ModelProducer(model).propose(dict(JOB), _repo(tmp_path))
    assert len(model.calls) == 2


def test_propose_model_down_no_retry(tmp_path):
    model = FakeModel([TimeoutError("ollama timeout"), VALID])
    with pytest.raises(ProducerError, match="model lane failed"):
        ModelProducer(model).propose(dict(JOB), _repo(tmp_path))
    assert len(model.calls) == 1
