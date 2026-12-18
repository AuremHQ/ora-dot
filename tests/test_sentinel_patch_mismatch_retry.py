"""G2 live proof 2026-12-17/18 (job a567789b800bf9ec): producer
proposal parse ho gaya, par patch apply sandbox me fail hua —
"patch old text not found exactly once in
backend\\ora_dot\\sentinel.py" (22:58 EST att1, phir 23:24 EST
att2 escalated). Wajah: asal bug #316 se fix ho chuka tha, file
badal gayi thi, model purana/stale old text bhej raha tha. Parse
stage par old-text validate hi nahi hota tha, isliye corrective
retry ka mauka mila hi nahi aur poora job attempt jal gaya.

Fix: parse_proposal har old/new edit ka old current file me
exactly-once verify kare (content add-edit aur nayi file wale
edit chhod kar); mismatch = ProducerError, jisse propose() ki
existing EK corrective retry exact error + file ki FRESH asal
content ke sath dobara proposal mangti hai.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sentinel_producer import ModelProducer, ProducerError, parse_proposal

FP = "a567789b800bf9ec"
REG = f"tests/test_regression_{FP}.py"
JOB = {"job_id": "job-x", "fingerprint": FP,
       "title": "calc add wrong", "category": "normal",
       "event": {"kind": "error", "component": "calc",
                 "title": "calc add wrong",
                 "message": "ValueError: add(2,3) gave -1 "
                            "in calc.py line 2"}}


class FakeModel:
    def __init__(self, replies, on_first=None):
        self.replies = list(replies)
        self.calls = []
        self.on_first = on_first

    def chat(self, messages, tools=None, model=None):
        self.calls.append(messages)
        if len(self.calls) == 1 and self.on_first:
            self.on_first()
        reply = self.replies.pop(0) if self.replies else ""
        if isinstance(reply, Exception):
            raise reply
        return {"role": "assistant", "content": reply}


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n")
    (repo / "tests" / "test_calc.py").write_text(
        "def test_add():\n    assert True\n")
    return repo


def _proposal(old):
    return json.dumps({
        "diagnosis": "add subtracts",
        "test_path": REG,
        "edits": [
            {"path": REG,
             "content": "def test_add():\n"
                        "    assert 2 + 3 == 5\n"},
            {"path": "calc.py", "old": old,
             "new": "return a + b"}]})


# Live shape: file badal chuki, model ka old stale hai.
STALE = _proposal("return a * b  # purana code")
VALID = _proposal("return a - b")


def test_parse_refuses_stale_old_text(tmp_path):
    with pytest.raises(
            ProducerError,
            match="patch old text not found exactly once"):
        parse_proposal(STALE, _repo(tmp_path), fingerprint=FP)


def test_parse_refuses_old_text_found_twice(tmp_path):
    repo = _repo(tmp_path)
    (repo / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n"
        "def sub(a, b):\n    return a - b\n")
    with pytest.raises(
            ProducerError,
            match="patch old text not found exactly once"):
        parse_proposal(VALID, repo, fingerprint=FP)


def test_propose_corrective_retry_after_patch_mismatch(tmp_path):
    repo = _repo(tmp_path)

    def mutate():
        # retry se pehle file aur badal gayi: fresh content
        # retry prompt me aani chahiye, purani nahi.
        (repo / "calc.py").write_text(
            "# fresh-marker-2318\n"
            "def add(a, b):\n    return a - b\n")

    model = FakeModel([STALE, VALID], on_first=mutate)
    proposal = ModelProducer(model).propose(dict(JOB), repo)
    assert proposal["test_path"] == REG
    assert len(model.calls) == 2
    retry_prompt = "\n".join(m["content"] for m in model.calls[1])
    assert "patch old text not found exactly once" in retry_prompt
    assert "fresh-marker-2318" in retry_prompt
    assert "verbatim" in retry_prompt


def test_propose_two_stale_replies_error_two_calls(tmp_path):
    model = FakeModel([STALE, STALE])
    with pytest.raises(
            ProducerError,
            match="patch old text not found exactly once"):
        ModelProducer(model).propose(dict(JOB), _repo(tmp_path))
    assert len(model.calls) == 2


def test_parse_sequential_edits_same_file_ok(tmp_path):
    # Sandbox apply sequential hai: pehla edit dusre ka old
    # banata hai, ye valid proposal refuse nahi hona chahiye.
    reply = json.dumps({
        "diagnosis": "x", "test_path": "tests/test_calc.py",
        "edits": [
            {"path": "calc.py", "old": "return a - b",
             "new": "return a + b"},
            {"path": "calc.py", "old": "return a + b",
             "new": "return b + a"}]})
    proposal = parse_proposal(reply, _repo(tmp_path))
    assert len(proposal["patch"]["edits"]) == 2


def test_parse_new_file_and_content_edits_unaffected(tmp_path):
    proposal = parse_proposal(VALID, _repo(tmp_path),
                              fingerprint=FP)
    paths = [e["path"] for e in proposal["patch"]["edits"]]
    assert paths == [REG, "calc.py"]
