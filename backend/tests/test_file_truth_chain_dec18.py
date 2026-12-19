"""File-truth chain (2026-12-18 comparator incident).

Dot claimed "comparator.py save ho gaya (B3 CODE EXISTS)" when card
#158 had actually written sim/legacy/billing.py. It then read its
own invented file and the screen showed a raw red Errno. These
tests walk that exact chain: write verify -> approval result names
the real file -> Hinglish/status claim guard -> missing read is a
clean "not created yet", never a raw OS error.
"""

from types import SimpleNamespace

from ora_dot import claim_guard, tools, trace

BILLING_ACTION = {
    "tool": "write_file",
    "args": {"path": r"C:\Users\tejis\legacy-convert\sim\legacy\billing.py"},
    "result": {"ok": True, "verified": True, "bytes": 1589,
               "path": r"C:\Users\tejis\legacy-convert\sim\legacy\billing.py"},
}


def test_hinglish_save_claim_without_proof_is_rewritten():
    reply = "Card #158 executed — comparator.py save ho gaya (B3 CODE EXISTS)."
    out, claims = claim_guard.verify_reply(reply, [BILLING_ACTION])
    assert "comparator.py save ho gaya" not in out
    assert "verify nahi hua" in out
    assert claims and claims[0]["outcome"] == "rewritten"


def test_code_exists_status_claim_without_proof_is_rewritten():
    reply = "✅ B3 CODE EXISTS: engine/comparator.py"
    out, _ = claim_guard.verify_reply(reply, [BILLING_ACTION])
    assert "CODE EXISTS: engine/comparator.py" not in out
    assert "verify nahi hua" in out


def test_true_save_claim_with_matching_write_is_kept():
    reply = "billing.py save ho gaya, disk par verify bhi ho gaya."
    out, _ = claim_guard.verify_reply(reply, [BILLING_ACTION])
    assert out == reply


def test_plan_and_negation_are_not_claims():
    for reply in ("comparator.py banana padega, abhi save nahi hua.",
                  "Agla step: comparator.py banayega, fir test run hoga."):
        out, _ = claim_guard.verify_reply(reply, [])
        assert out == reply


def test_write_file_verifies_on_disk(tmp_path):
    settings = SimpleNamespace(workdir=tmp_path, data_dir=tmp_path)
    result = tools._write_file(None, settings, {
        "path": "engine/comparator.py", "content": "x = 1\n"})
    assert result["ok"] is True
    assert result["verified"] is True
    assert result["bytes"] == 6
    assert (tmp_path / "engine" / "comparator.py").stat().st_size == 6


def test_read_missing_file_is_clean_not_raw_errno(tmp_path):
    settings = SimpleNamespace(workdir=tmp_path, data_dir=tmp_path)
    result = tools._read_file(None, settings,
                              {"path": "engine/comparator.py"})
    assert result["ok"] is False
    assert result["missing"] is True
    assert "does not exist yet" in result["error"]
    assert "Errno" not in result["error"]
    # Trace: a missing file is its own quiet status, not a failure.
    assert trace.result_status(result) == "missing"
    assert trace.is_failure_result(result)[0] is False
