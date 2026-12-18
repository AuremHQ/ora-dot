"""Camera access (Teji 2026-12-16): camera button in chat, click opens
the popup, browser permission, live feed, photo capture as a chat
attachment, tracks stop on close. Feed stays in the browser — no
stream to the server. Dot must not claim it has no camera ability;
vision (understanding a photo) is a separate truth."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _popup():
    return (ROOT / "frontend/src/components/CameraPopup.tsx").read_text("utf-8")


def _app():
    return (ROOT / "frontend/src/App.tsx").read_text("utf-8")


def test_camera_button_in_composer_and_popup_mounted():
    app = _app()
    assert 'aria-label="Open camera"' in app
    assert "<CameraPopup" in app
    assert "setCameraOpen(true)" in app


def test_popup_permission_live_feed_and_stop_tracks():
    src = _popup()
    assert "navigator.mediaDevices.getUserMedia" in src
    assert "facingMode" in src
    assert "<video" in src and "autoPlay" in src and "playsInline" in src
    # Close = stop every track (camera light off)
    assert "getTracks()" in src and ".stop()" in src
    assert "Close camera" in src


def test_popup_capture_flip_minimize():
    src = _popup()
    assert "Take photo" in src
    assert "toBlob" in src and "new File" in src
    assert "onCapture" in src
    # front/back flip + minimize/maximize
    assert '"user"' in src and '"environment"' in src
    assert "minimized" in src and "aria-expanded" in src


def test_popup_error_states_and_privacy_line():
    src = _popup()
    assert "NotAllowedError" in src  # permission denied
    assert "NotFoundError" in src  # no camera
    assert "isSecureContext" in src  # http -> https route
    assert "dot.auremcto.com" in src
    assert "Try again" in src
    # Privacy truth in the popup
    assert "no stream goes to the server" in src


def test_capture_goes_through_existing_attachment_route():
    app = _app()
    # Capture uses the same preview-chip route as a file attach
    assert "addAttachmentFiles([file])" in app


def test_dot_prompt_camera_sach_vision_alag():
    agent = (ROOT / "backend/ora_dot/agent.py").read_text("utf-8")
    assert "CAMERA_RULE" in agent
    assert "camera button" in agent.lower()
    assert "never say you have no camera" in agent.lower()


def test_gap_gate_camera_refusal_does_not_forge():
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    from ora_dot.gap_detection import classify_gap, NO_GAP
    r = classify_gap(
        "camera kholo, live feed dikhao",
        reply="Mere paas camera access ki ability nahi hai",
        registry=[])
    assert r.category == NO_GAP, r
    assert "camera" in (r.evidence + r.reason).lower()
