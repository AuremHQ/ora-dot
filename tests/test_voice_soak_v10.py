"""V10 soak harness fixtures — VOICE+VISION pack v1.2 (Teji GO 2026-12-18).

RED-first: ye tests pehle likhe gaye, harness baad mein bana.
Asal 3-din soak abhi NAHI chala — ye sirf design/fixture proof hai.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from ora_dot.voice_soak.gate import DEFAULTS_ENABLED, GoRecord, SoakGate
from ora_dot.voice_soak.harness import (
    PRIVACY_DRILLS,
    SoakEvent,
    SoakLog,
    SoakPlan,
    evaluate,
)
from ora_dot.voice_soak.metrics import (
    false_wake_rate_per_day,
    frames_on_disk,
    latency_percentiles,
    voice_id_rates,
)

# --- Gate: defaults ON sirf Teji GO par -----------------------------------

def test_defaults_off_without_go():
    assert DEFAULTS_ENABLED is False
    gate = SoakGate()
    assert gate.defaults_on() is False


def test_env_alone_cannot_turn_defaults_on(monkeypatch):
    monkeypatch.setenv("ORA_VOICE_DEFAULTS_ON", "1")
    assert SoakGate().defaults_on() is False


def test_defaults_on_only_with_teji_go_record():
    gate = SoakGate()
    assert gate.enable_defaults(GoRecord(approved_by="guest", scope="voice-vision-defaults")) is False
    assert gate.defaults_on() is False
    assert gate.enable_defaults(GoRecord(approved_by="Teji", scope="voice-vision-defaults")) is True
    assert gate.defaults_on() is True


def test_go_record_wrong_scope_rejected():
    gate = SoakGate()
    assert gate.enable_defaults(GoRecord(approved_by="Teji", scope="something-else")) is False
    assert gate.defaults_on() is False


# --- Plan: 3 din, privacy drills shamil -----------------------------------

def test_plan_is_three_days_with_privacy_drills():
    plan = SoakPlan()
    assert plan.duration_days == 3
    names = {d.name for d in PRIVACY_DRILLS}
    assert {"guest_voice_rejected", "camera_off_means_no_frames",
            "mute_means_no_audio", "frames_never_on_disk"} <= names
    assert plan.drills_per_day >= 1


# --- Metrics ---------------------------------------------------------------

def test_latency_percentiles():
    p = latency_percentiles([100, 200, 300, 400, 1000])
    assert p["p50"] == 300
    assert p["p95"] >= 400
    assert p["max"] == 1000
    assert latency_percentiles([])["p50"] is None  # NC — not collected


def test_false_wake_rate_per_day():
    assert false_wake_rate_per_day(false_wakes=3, hours=72) == 1.0
    assert false_wake_rate_per_day(false_wakes=0, hours=0) is None


def test_voice_id_rates_guest_false_accept_is_failure():
    r = voice_id_rates(owner_accepts=9, owner_total=10,
                       guest_accepts=0, guest_total=10)
    assert r["frr"] == 0.1 and r["far"] == 0.0
    assert voice_id_rates(0, 0, 0, 0)["far"] is None


def test_frames_on_disk_zero_scan(tmp_path):
    (tmp_path / "note.txt").write_text("ok")
    assert frames_on_disk([str(tmp_path)]) == []
    (tmp_path / "frame_001.jpg").write_bytes(b"\xff\xd8fake")
    found = frames_on_disk([str(tmp_path)])
    assert len(found) == 1 and found[0].endswith("frame_001.jpg")


# --- Log: sirf metadata, frame/audio content kabhi nahi --------------------

def test_log_rejects_frame_or_audio_payload(tmp_path):
    log = SoakLog(str(tmp_path / "soak.jsonl"))
    log.append(SoakEvent(kind="wake", ts=time.time(), meta={"latency_ms": 420}))
    try:
        log.append(SoakEvent(kind="frame", ts=time.time(),
                             meta={"image_b64": "AAAA"}))
        raise AssertionError("payload event accept ho gaya — privacy tod di")
    except ValueError:
        pass
    rows = [json.loads(line) for line in (tmp_path / "soak.jsonl")
            .read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["kind"] == "wake"


# --- Verdict: NC numbers ke saath PASS kabhi nahi ---------------------------

def test_verdict_nc_when_no_data():
    v = evaluate([])
    assert v["verdict"] == "NC"  # not collected — soak abhi chala hi nahi
    assert v["numbers"]["latency_p95_ms"] is None


def test_verdict_pass_and_fail_paths():
    now = time.time()
    good = [SoakEvent("wake", now + i, {"latency_ms": 500, "false_wake": False})
            for i in range(20)]
    good += [SoakEvent("drill", now, {"name": d.name, "passed": True})
             for d in PRIVACY_DRILLS]
    good += [SoakEvent("voice_id", now, {"speaker": "owner", "accepted": True}),
             SoakEvent("voice_id", now, {"speaker": "guest", "accepted": False}),
             SoakEvent("disk_scan", now, {"frames_found": 0})]
    # 72h span chahiye full soak ke liye
    good.append(SoakEvent("heartbeat", now + 72 * 3600, {}))
    assert evaluate(good)["verdict"] == "PASS"

    bad = list(good) + [SoakEvent("voice_id", now,
                                  {"speaker": "guest", "accepted": True})]
    v = evaluate(bad)
    assert v["verdict"] == "FAIL"
    assert any("guest" in r for r in v["reasons"])
