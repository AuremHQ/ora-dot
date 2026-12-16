"""F2a OCR + F2b VLM vision skills (Self-Ability v3).

Fixtures are generated in code (stdlib PNG writer) because the snapshot
push route is UTF-8 only — no binary fixture files. Real OCR/VLM runs
need Teji's PC / a downloaded model and are NOT exercised here; engines
and HTTP are faked, and the no-engine / no-model paths must return a
download/approval card instead of crashing or downloading anything.
"""
import json
import struct
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from ora_dot.vision import ocr, router, vlm


def make_png(path: Path, w=64, h=32, rgb=(255, 255, 255)):
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    path.write_bytes(png)
    return path


@pytest.fixture()
def text_image(tmp_path):
    return make_png(tmp_path / "screenshot_invoice.png")


@pytest.fixture()
def scene_image(tmp_path):
    return make_png(tmp_path / "photo_garage.jpg.png", rgb=(90, 120, 60))


# ---- F2a OCR -----------------------------------------------------------

def test_ocr_uses_injected_engine_and_returns_text(text_image):
    out = ocr.read_text(text_image, engines=[lambda p: "Invoice 42 total 100"])
    assert out["status"] == "ok"
    assert out["text"] == "Invoice 42 total 100"
    assert out["engine"]


def test_ocr_no_engine_returns_card_not_crash(text_image, monkeypatch):
    monkeypatch.setattr(ocr, "detect_engines", list)
    out = ocr.read_text(text_image)
    assert out["status"] == "engine_missing"
    card = out["card"]
    assert card["requires_approval"] is True
    assert card["download_gb"] == 0  # Windows built-in OCR: zero download
    assert "Windows" in card["engine"]


def test_ocr_never_pip_installs():
    src = Path(ocr.__file__).read_text()
    assert "pip install" not in src and "pip_install" not in src


def test_ocr_missing_file_is_plain_error(tmp_path):
    out = ocr.read_text(tmp_path / "nope.png", engines=[lambda p: "x"])
    assert out["status"] == "error"


# ---- F2b VLM -----------------------------------------------------------

class FakeResp:
    def __init__(self, payload):
        self._p = payload
    def json(self):
        return self._p
    def raise_for_status(self):
        pass


def test_vlm_model_missing_returns_download_card(scene_image):
    def fake_get(url, **kw):
        return FakeResp({"models": [{"name": "qwen3:8b"}]})
    out = vlm.describe(scene_image, http_get=fake_get)
    assert out["status"] == "model_missing"
    card = out["card"]
    assert card["model"] == vlm.DEFAULT_MODEL
    assert 5.0 <= card["download_gb"] <= 7.0
    assert card["vram_gb"] <= 8
    assert card["requires_approval"] is True
    assert card["est_minutes"]  # size+time on the card


def test_vlm_describes_when_model_present(scene_image):
    def fake_get(url, **kw):
        return FakeResp({"models": [{"name": vlm.DEFAULT_MODEL}]})
    def fake_post(url, json=None, **kw):
        assert json["messages"][0]["images"]  # base64 to local Ollama
        return FakeResp({"message": {"content": "A garage with a car."}})
    out = vlm.describe(scene_image, http_get=fake_get, http_post=fake_post)
    assert out["status"] == "ok"
    assert "garage" in out["description"]


def test_vlm_download_refused_without_approval():
    out = vlm.request_download(approved=False)
    assert out["status"] == "refused"
    assert "approval" in out["reason"]


def test_vlm_fallback_model_is_smaller():
    assert vlm.MODELS["moondream"]["download_gb"] < \
        vlm.MODELS[vlm.DEFAULT_MODEL]["download_gb"]


# ---- Router ------------------------------------------------------------

def test_router_text_hint_goes_ocr(text_image):
    assert router.classify(text_image, hint="screenshot") == "ocr"
    assert router.classify(text_image, hint="document") == "ocr"


def test_router_scene_hint_goes_vlm(scene_image):
    assert router.classify(scene_image, hint="photo") == "vlm"
    assert router.classify(scene_image, hint="scene") == "vlm"


def test_router_auto_dense_text_stays_ocr(text_image):
    out = router.route(text_image, ocr_fn=lambda p: {
        "status": "ok", "text": " ".join(["word"] * 40), "engine": "fake"},
        vlm_fn=lambda p, q=None: {"status": "ok", "description": "x"})
    assert out["route"] == "ocr"


def test_router_auto_sparse_text_falls_to_vlm(scene_image):
    out = router.route(scene_image, ocr_fn=lambda p: {
        "status": "ok", "text": "hi", "engine": "fake"},
        vlm_fn=lambda p, q=None: {"status": "ok", "description": "a scene"})
    assert out["route"] == "vlm"
    assert out["description"] == "a scene"


# ---- Manifests (P4 whitelist / Darja 1) --------------------------------

@pytest.mark.parametrize("name", ["read-image-text", "describe-image"])
def test_skill_manifest_valid_darja1_no_new_deps(name):
    p = (ROOT / "backend/ora_dot/vision/skills" / name / "skill.json")
    data = json.loads(p.read_text())
    assert data["name"] == name
    assert data["risk_class"] == "low"          # Darja 1
    assert data["dependencies"] == []           # P4: zero new pip deps
    try:
        from ora_dot.forge.manifest import validate_manifest
    except ImportError:
        pytest.skip("forge package not in this tree (on main)")
    validate_manifest(data)  # must not raise
