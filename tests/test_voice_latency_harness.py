"""Jarvis v4 P0 harness tests — maths + fixture shape, no audio, no network."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "voice_latency", ROOT / "scripts" / "voice_latency.py")
vl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vl)


def test_targets_match_blueprint():
    assert vl.TARGETS_MS["wake_to_chime"] == (400, False)
    assert vl.TARGETS_MS["speech_end_to_reply"] == (3500, False)
    assert vl.TARGETS_MS["time_query_reply"] == (1500, True)
    assert vl.TARGETS_MS["barge_in_stop"] == (150, True)
    assert vl.WER_TARGET == 0.15 and vl.INTENT_TARGET == 0.90


def test_pass_needs_10_runs_and_p95_inside():
    assert vl.summarise_step("wake_to_chime", [100] * 9)["status"] == "MISS"
    assert vl.summarise_step("wake_to_chime", [100] * 10)["status"] == "PASS"
    assert vl.summarise_step("wake_to_chime", [100] * 9 + [999])["status"] == "MISS"
    assert vl.summarise_step("wake_to_chime", [])["status"] == "NOT MEASURED"


def test_median_and_p95_reported():
    r = vl.summarise_step("speech_end_to_transcript", list(range(100, 1100, 100)))
    assert r["median_ms"] == 550 and r["p95_ms"] == 1000


def test_wer_and_intent():
    assert vl.wer("chrome kholo", "chrome kholo") == 0.0
    acc = vl.accuracy_report([
        {"reference": "kya time hua", "hypothesis": "kya time hua",
         "expected_intent": "time_query", "heard_intent": "time_query"},
        {"reference": "chrome kholo", "hypothesis": "chrome band karo",
         "expected_intent": "open_app", "heard_intent": "stop_speech"},
    ])
    assert acc["intent_accuracy"] == 0.5 and acc["intent_status"] == "MISS"
    assert acc["wer"] > 0.15 and acc["wer_status"] == "MISS"


def test_fixtures_shape():
    result = vl.check_fixtures()
    assert result["status"] == "PASS", result
    assert result["hinglish_lines"] == 50
    assert result["intent_commands"] == 20
    assert result["hinglish_categories"] == {
        "names": 10, "commands": 25, "code_mix": 15}


def test_self_test():
    assert "PASS" in vl.self_test()["self_test"]
