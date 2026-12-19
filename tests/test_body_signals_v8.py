"""V8 POINTING + BODY fixture (VOICE+VISION pack v1.2, Teji GO
2026-12-18 15:56 EST). No camera, no MediaPipe, no download: the
detector is a fake feeding derived numerics only.

Hard rules under test:
- signals: hand_raise / pointing / wave / open_palm / fist /
  body_presence, derived numeric only, frames NEVER persisted
- pointing target resolver (fixture geometry)
- gesture = nudge only, NEVER a command, NEVER a hard-gate approval
- CPU budget fixture (frame-skip / degrade, never block voice)
- camera off -> layer silent, voice-only, no error spam
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import body_signals as bs

TREE = Path(__file__).resolve().parents[1]


def _lm(x=0.5, y=0.5, conf=0.9):
    return bs.Landmark(x=x, y=y, confidence=conf)


def _hand(**kw):
    base = {
        "handedness": "right",
        "wrist": _lm(0.5, 0.6),
        "index_tip": _lm(0.5, 0.3),
        "index_base": _lm(0.5, 0.45),
        "middle_tip": _lm(0.55, 0.32),
        "pinky_tip": _lm(0.62, 0.4),
        "thumb_tip": _lm(0.42, 0.45),
        "palm_center": _lm(0.5, 0.5),
        "finger_extension": (1.0, 1.0, 1.0, 1.0, 1.0),  # thumb..pinky 0..1
        "confidence": 0.92,
    }
    base.update(kw)
    return bs.HandObservation(**base)


def _body(**kw):
    base = {
        "present": True,
        "shoulder_left": _lm(0.4, 0.35),
        "shoulder_right": _lm(0.6, 0.35),
        "nose": _lm(0.5, 0.25),
        "confidence": 0.9,
    }
    base.update(kw)
    return bs.BodyObservation(**base)


# --- signal interface -------------------------------------------------

def test_all_six_signals_exist():
    assert {s.value for s in bs.BodySignalKind} == {
        "hand_raise", "pointing", "wave", "open_palm", "fist",
        "body_presence",
    }


def test_open_palm_detected_from_numerics():
    layer = bs.BodySignalLayer(camera_on=True)
    out = layer.observe(bs.Observation(hands=(_hand(),), body=_body(), ts_ms=1000))
    kinds = [s.kind for s in out]
    assert bs.BodySignalKind.OPEN_PALM in kinds
    assert bs.BodySignalKind.BODY_PRESENCE in kinds


def test_fist_detected():
    layer = bs.BodySignalLayer(camera_on=True)
    fist = _hand(finger_extension=(0.1, 0.1, 0.1, 0.1, 0.1))
    out = layer.observe(bs.Observation(hands=(fist,), body=_body(), ts_ms=1000))
    assert bs.BodySignalKind.FIST in [s.kind for s in out]
    assert bs.BodySignalKind.OPEN_PALM not in [s.kind for s in out]


def test_pointing_detected_index_only():
    layer = bs.BodySignalLayer(camera_on=True)
    pt = _hand(finger_extension=(0.2, 1.0, 0.1, 0.1, 0.1))
    out = layer.observe(bs.Observation(hands=(pt,), body=_body(), ts_ms=1000))
    sig = [s for s in out if s.kind is bs.BodySignalKind.POINTING]
    assert sig and sig[0].point is not None
    assert 0.0 <= sig[0].point[0] <= 1.0 and 0.0 <= sig[0].point[1] <= 1.0


def test_hand_raise_wrist_above_shoulder():
    layer = bs.BodySignalLayer(camera_on=True)
    raised = _hand(wrist=_lm(0.5, 0.15), palm_center=_lm(0.5, 0.12))
    out = layer.observe(bs.Observation(hands=(raised,), body=_body(), ts_ms=1000))
    assert bs.BodySignalKind.HAND_RAISE in [s.kind for s in out]
    low = bs.BodySignalLayer(camera_on=True)
    out2 = low.observe(bs.Observation(hands=(_hand(),), body=_body(), ts_ms=1000))
    assert bs.BodySignalKind.HAND_RAISE not in [s.kind for s in out2]


def test_wave_needs_oscillation_over_time():
    layer = bs.BodySignalLayer(camera_on=True)
    kinds = []
    for i, x in enumerate([0.40, 0.55, 0.40, 0.55, 0.40]):
        h = _hand(wrist=_lm(x, 0.15), palm_center=_lm(x, 0.12))
        out = layer.observe(bs.Observation(hands=(h,), body=_body(), ts_ms=1000 + i * 150))
        kinds += [s.kind for s in out]
    assert bs.BodySignalKind.WAVE in kinds
    still = bs.BodySignalLayer(camera_on=True)
    kinds2 = []
    for i in range(5):
        h = _hand(wrist=_lm(0.5, 0.15), palm_center=_lm(0.5, 0.12))
        kinds2 += [s.kind for s in still.observe(
            bs.Observation(hands=(h,), body=_body(), ts_ms=1000 + i * 150))]
    assert bs.BodySignalKind.WAVE not in kinds2


def test_body_presence_absent_no_signal():
    layer = bs.BodySignalLayer(camera_on=True)
    out = layer.observe(bs.Observation(hands=(), body=_body(present=False), ts_ms=1))
    assert out == ()


def test_low_confidence_ignored():
    layer = bs.BodySignalLayer(camera_on=True)
    out = layer.observe(bs.Observation(
        hands=(_hand(confidence=0.2),), body=_body(confidence=0.2), ts_ms=1))
    assert out == ()


# --- derived numeric only, frames never persisted ---------------------

def test_signal_payload_is_numeric_only():
    layer = bs.BodySignalLayer(camera_on=True)
    out = layer.observe(bs.Observation(hands=(_hand(),), body=_body(), ts_ms=1000))
    for sig in out:
        payload = sig.to_payload()
        assert set(payload) <= {"kind", "confidence", "ts_ms", "point", "handedness"}
        for v in payload.values():
            assert not isinstance(v, (bytes, bytearray))


def test_no_frame_persistence_api_and_no_disk_writes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    layer = bs.BodySignalLayer(camera_on=True)
    for i in range(20):
        layer.observe(bs.Observation(hands=(_hand(),), body=_body(), ts_ms=i * 100))
    assert list(tmp_path.iterdir()) == []  # nothing written, ever
    src = (TREE / "backend/ora_dot/body_signals.py").read_text()
    for banned in ("open(", "write_bytes", "write_text", "imwrite", "VideoWriter",
                   "sqlite", "requests", "urllib", "socket"):
        assert banned not in src, banned


def test_observation_rejects_raw_frame():
    with pytest.raises(TypeError):
        bs.Observation(hands=(), body=None, ts_ms=1, frame=b"\xff\xd8")  # type: ignore[call-arg]


def test_no_mediapipe_import_no_download_in_module():
    src = (TREE / "backend/ora_dot/body_signals.py").read_text()
    assert "import mediapipe" not in src and "from mediapipe" not in src
    assert "pip install" not in src


# --- pointing target resolver fixture ---------------------------------

TARGETS = (
    bs.PointTarget(id="mic_button", label="Mic", rect=(0.0, 0.8, 0.2, 1.0)),
    bs.PointTarget(id="chat_card", label="Chat", rect=(0.3, 0.2, 0.7, 0.8)),
    bs.PointTarget(id="settings", label="Settings", rect=(0.85, 0.0, 1.0, 0.15)),
)


def test_resolver_hits_containing_target():
    hit = bs.resolve_point((0.5, 0.5), TARGETS)
    assert hit is not None and hit.target_id == "chat_card" and hit.inside


def test_resolver_nearest_within_tolerance_else_none():
    near = bs.resolve_point((0.24, 0.9), TARGETS, tolerance=0.08)
    assert near is not None and near.target_id == "mic_button" and not near.inside
    assert bs.resolve_point((0.5, 0.05), TARGETS, tolerance=0.05) is None


def test_resolver_ray_from_index_direction():
    # index base (0.5,0.45) -> tip (0.5,0.3): ray points up, hits settings? no:
    # straight up x=0.5 misses all rects except chat_card behind; resolver
    # must use ray, not just tip position.
    hit = bs.resolve_pointing_ray(origin=(0.9, 0.5), direction=(0.0, -1.0),
                                  targets=TARGETS)
    assert hit is not None and hit.target_id == "settings"
    assert bs.resolve_pointing_ray(origin=(0.5, 0.9), direction=(0.0, 1.0),
                                   targets=TARGETS) is None


def test_resolver_overlap_picks_smallest_rect():
    targets = TARGETS + (bs.PointTarget(id="inner", label="In",
                                        rect=(0.45, 0.45, 0.55, 0.55)),)
    hit = bs.resolve_point((0.5, 0.5), targets)
    assert hit.target_id == "inner"


# --- gesture = nudge only, never command, hard-gate banned ------------

def test_gesture_produces_nudge_not_command():
    layer = bs.BodySignalLayer(camera_on=True)
    pt = _hand(finger_extension=(0.2, 1.0, 0.1, 0.1, 0.1),
               index_tip=_lm(0.5, 0.5), index_base=_lm(0.5, 0.65))
    out = layer.observe(bs.Observation(hands=(pt,), body=_body(), ts_ms=1000),
                        targets=TARGETS)
    nudges = [s.to_nudge() for s in out]
    assert nudges and all(n.kind == "nudge" for n in nudges)
    for n in nudges:
        assert n.command is None
        assert n.requires_voice_confirmation is True
    pointing = [n for n in nudges if n.signal is bs.BodySignalKind.POINTING]
    assert pointing and pointing[0].target_id == "chat_card"


def test_gesture_can_never_approve_hard_gate():
    layer = bs.BodySignalLayer(camera_on=True)
    for ext in [(1, 1, 1, 1, 1), (0.1,) * 5, (0.2, 1, 0.1, 0.1, 0.1)]:
        out = layer.observe(bs.Observation(
            hands=(_hand(finger_extension=ext),), body=_body(), ts_ms=1000))
        for sig in out:
            assert bs.gesture_approves_hard_gate(sig) is False
            with pytest.raises(bs.GestureHardGateBanned):
                bs.require_hard_gate_approval(sig)


def test_no_command_execution_surface():
    for name in dir(bs):
        low = name.lower()
        assert "execute" not in low and "approve" not in low.replace(
            "gesture_approves_hard_gate", "").replace(
            "require_hard_gate_approval", ""), name


# --- camera off: layer silent, voice-only -----------------------------

def test_camera_off_silent_voice_only():
    layer = bs.BodySignalLayer(camera_on=False)
    assert layer.mode == "voice_only"
    for i in range(10):
        assert layer.observe(bs.Observation(
            hands=(_hand(),), body=_body(), ts_ms=i * 100), targets=TARGETS) == ()
    assert layer.errors == ()  # chup: no error spam
    layer.set_camera(True)
    assert layer.mode == "voice_plus_body"
    assert layer.observe(bs.Observation(hands=(_hand(),), body=_body(), ts_ms=9999))
    layer.set_camera(False)
    assert layer.observe(bs.Observation(hands=(_hand(),), body=_body(), ts_ms=99999)) == ()


def test_camera_off_clears_wave_history():
    layer = bs.BodySignalLayer(camera_on=True)
    for i, x in enumerate([0.40, 0.55, 0.40]):
        layer.observe(bs.Observation(
            hands=(_hand(wrist=_lm(x, 0.15), palm_center=_lm(x, 0.12)),),
            body=_body(), ts_ms=i * 150))
    layer.set_camera(False)
    layer.set_camera(True)
    out = layer.observe(bs.Observation(
        hands=(_hand(wrist=_lm(0.55, 0.15), palm_center=_lm(0.55, 0.12)),),
        body=_body(), ts_ms=5000))
    assert bs.BodySignalKind.WAVE not in [s.kind for s in out]


# --- CPU budget fixture ------------------------------------------------

def test_cpu_budget_defaults_and_frame_skip():
    budget = bs.CpuBudget()
    assert budget.target_fps <= 15
    assert budget.max_ms_per_frame <= 33
    assert budget.degrade_order[0] == "skip_frames"
    sched = bs.FrameScheduler(budget)
    # 60fps camera in, budget 10fps: most frames skipped, voice never blocked
    accepted = [sched.accept(ts_ms=i * 16, infer_ms=5) for i in range(60)]
    assert 8 <= sum(accepted) <= 12


def test_cpu_budget_degrades_when_inference_slow():
    sched = bs.FrameScheduler(bs.CpuBudget(target_fps=10, max_ms_per_frame=33))
    for i in range(30):
        sched.accept(ts_ms=i * 100, infer_ms=80)  # way over budget
    assert sched.effective_fps < 10
    assert sched.degraded is True
    # recovers when inference is fast again
    for i in range(60):
        sched.accept(ts_ms=10000 + i * 500, infer_ms=4)
    assert sched.effective_fps >= 10 or not sched.degraded


def test_cpu_budget_never_blocks_voice_flag():
    assert bs.CpuBudget().blocks_voice is False


# --- download list: list only, nothing downloaded ---------------------

def test_download_list_license_and_size_no_download():
    items = {d.name: d for d in bs.MEDIAPIPE_DOWNLOAD_LIST}
    assert "gesture_recognizer.task" in items
    assert "pose_landmarker_lite.task" in items
    assert "mediapipe (pip wheel, win_amd64)" in items
    for d in items.values():
        assert d.license == "Apache-2.0"
        assert d.size_mb > 0
        assert d.downloaded is False
        assert d.needs_teji_go is True
    total = sum(d.size_mb for d in items.values())
    assert total < 60  # poora pack halka hai, heavy pose excluded
    assert not any("heavy" in n for n in items)
