"""Vision tool chain link (Teji 2026-12-16): photo -> tool -> sach.

Chain jo tooti thi: vision/ocr+vlm+router code tha, par
  1. frontend image bytes bhejta hi nahi tha ("cannot see images yet"),
  2. chat tool registry me vision tool tha hi nahi,
  3. chat skill registry me vision skill thi hi nahi, isliye
     gap_detection har baar ABILITY_MISSING -> forge -> aborted job.
Ye tests har link ko pin karte hain. VLM model download NAHI hota:
model missing par honest msg, OCR (Windows built-in, 0 GB) chalta hai.
"""
import base64
import json
import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from ora_dot import gap_detection, skills
from ora_dot.vision import chat_link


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


def settings(tmp_path):
    return SimpleNamespace(data_dir=tmp_path / "data",
                           workdir=tmp_path)


# ---- link 3: chat skill registry me vision skill hai -------------------

def test_vision_skill_registered_and_routable():
    assert "vision-assistant" in skills.STARTER_SKILLS
    data = json.loads((ROOT / "backend/ora_dot/skills"
                       / "vision-assistant.json").read_text())
    skill = skills.parse_skill(data, "vision-assistant.json")
    assert "vision_read_image" in skill.tools
    registry = {skill.name: skill}
    # general fallback ke bina bhi photo wala msg vision par jaye
    general = json.loads((ROOT / "backend/ora_dot/skills"
                          / "general-assistant.json").read_text())
    registry["general-assistant"] = skills.parse_skill(
        general, "general-assistant.json")
    assert "vision_read_image" in registry["general-assistant"].tools
    picked = skills.match_skill(
        "ye photo dekho, isme kya hai [Attached image: camera.png]",
        registry)
    assert picked.name == "vision-assistant"


def test_gap_gate_no_longer_forges_for_vision():
    # Registry me vision skill hai -> mana par ABILITY_MISSING/forge
    # NAHI (wahi loop forge job aborted_restart par gaya tha).
    registry = {"vision-assistant": object(),
                "general-assistant": object()}
    out = gap_detection.classify_gap(
        "photo bheji hai, isme kya hai",
        reply="I cannot see images.", registry=registry)
    assert out.category != gap_detection.ABILITY_MISSING
    assert out.forge_allowed is False


# ---- link 2: tool registry ----------------------------------------------

def test_tool_registered_in_tools_module_source():
    # tools.py poora import sparse tree me nahi hota (25 modules);
    # wiring source-level pin hai, handler behaviour neeche test hai.
    src = (ROOT / "backend/ora_dot/tools.py").read_text()
    assert '"name": "vision_read_image"' in src
    assert '"vision_read_image": _vision_read_image' in src
    assert "vision_read_image" in skills.KNOWN_TOOLS
    gates = (ROOT / "backend/ora_dot/gates.py").read_text()
    mutating = gates.split("MUTATING_TOOLS = {", 1)[1].split("}", 1)[0]
    assert "vision_read_image" not in mutating  # read hai, card nahi


def test_member_lock_excludes_vision_tool():
    src = (ROOT / "backend/ora_dot/agent_double_lock.py").read_text()
    allowed = src.split("MEMBER_ALLOWED_TOOLS", 1)[1].split(")", 1)[0]
    assert "vision" not in allowed  # member = sirf web_search (G1)


# ---- link 1: attachment bytes -> disk -> tool ---------------------------

def test_save_image_attachment_validates_and_confines(tmp_path):
    s = settings(tmp_path)
    png = make_png(tmp_path / "x.png").read_bytes()
    out = chat_link.save_image_attachment(
        s, "../../evil.png", base64.b64encode(png).decode())
    assert out["ok"] is True
    saved = Path(out["path"])
    assert saved.is_file()
    assert (tmp_path / "data" / "attachments") in saved.parents
    assert "evil" not in saved.name  # filename kabhi path nahi banta


def test_save_image_attachment_rejects_fake_and_huge(tmp_path):
    s = settings(tmp_path)
    fake = base64.b64encode(b"not an image at all").decode()
    assert chat_link.save_image_attachment(s, "x.png", fake)["ok"] is False
    assert chat_link.save_image_attachment(
        s, "x.exe", fake)["ok"] is False
    assert chat_link.save_image_attachment(
        s, "x.png", "!!!not-base64!!!")["ok"] is False
    big = base64.b64encode(
        b"\x89PNG\r\n\x1a\n" + b"\x00" * (chat_link.MAX_IMAGE_BYTES + 1)
    ).decode()
    assert chat_link.save_image_attachment(s, "x.png", big)["ok"] is False


def test_attachment_marker_roundtrip(tmp_path):
    s = settings(tmp_path)
    png = make_png(tmp_path / "camera.png").read_bytes()
    out = chat_link.save_image_attachment(
        s, "camera.png", base64.b64encode(png).decode())
    marker = chat_link.attachment_marker("camera.png", out["path"])
    assert "cannot see images yet" not in marker
    assert chat_link.attachment_paths(s, f"ye dekho\n{marker}") == \
        [out["path"]]
    # Marker ke bahar ka path / dusri jagah ka path kabhi nahi uthta:
    assert chat_link.attachment_paths(
        s, "[Attached image: x.png — saved on this PC at "
           "C:\\Windows\\secret.png. Use the vision_read_image "
           "tool on that exact path to read it.]") == []


# ---- OCR route (0 GB) + model missing par honest msg --------------------

def test_read_image_ocr_dense_text_no_download(tmp_path):
    img = make_png(tmp_path / "screenshot_invoice.png")
    out = chat_link.read_image(
        settings(tmp_path), str(img),
        ocr_fn=lambda p: {"status": "ok", "engine": "fake",
                          "text": " ".join(["Invoice"] * 20)},
        vlm_fn=lambda p, q=None: {"status": "model_missing",
                                  "card": {"model": "qwen2.5vl:7b",
                                           "download_gb": 6.0}})
    assert out["ok"] is True
    assert out["route"] == "ocr"
    assert "Invoice" in out["text"]


def test_read_image_model_missing_is_honest_not_fake(tmp_path):
    img = make_png(tmp_path / "photo_garage.png")
    out = chat_link.read_image(
        settings(tmp_path), str(img), hint="photo",
        ocr_fn=lambda p: {"status": "ok", "engine": "fake",
                          "text": "EXIT"},
        vlm_fn=lambda p, q=None: {"status": "model_missing",
                                  "card": {"model": "qwen2.5vl:7b",
                                           "download_gb": 6.0,
                                           "requires_approval": True}})
    assert out["status"] == "model_missing"
    msg = out["message"]
    assert "qwen2.5vl:7b" in msg and "6" in msg
    assert "GO" in msg  # download bina GO nahi — saaf bolo
    assert "EXIT" in msg  # jo OCR mila wo bhi sach me batao
    # Scene ka jhootha dawa nahi:
    assert "garage" not in msg.lower()


def test_read_image_no_ocr_engine_honest_card(tmp_path):
    img = make_png(tmp_path / "screenshot.png")
    out = chat_link.read_image(
        settings(tmp_path), str(img), hint="screenshot",
        ocr_fn=lambda p: {"status": "engine_missing",
                          "card": {"download_gb": 0}},
        vlm_fn=lambda p, q=None: {"status": "model_missing",
                                  "card": {"model": "qwen2.5vl:7b",
                                           "download_gb": 6.0}})
    assert out["ok"] is False
    assert "0" in out["message"] or "Windows" in out["message"]


def test_read_image_rejects_non_image_and_missing(tmp_path):
    s = settings(tmp_path)
    txt = tmp_path / "notes.txt"
    txt.write_text("hello")
    assert chat_link.read_image(s, str(txt))["ok"] is False
    assert chat_link.read_image(
        s, str(tmp_path / "nope.png"))["ok"] is False


def test_context_block_carries_ocr_text_and_honesty(tmp_path):
    s = settings(tmp_path)
    png = make_png(tmp_path / "camera.png").read_bytes()
    saved = chat_link.save_image_attachment(
        s, "camera.png", base64.b64encode(png).decode())
    message = "ye dekho\n" + chat_link.attachment_marker(
        "camera.png", saved["path"])
    block = chat_link.attachment_context(
        s, message,
        ocr_fn=lambda p: {"status": "ok", "engine": "fake",
                          "text": " ".join(["Total"] * 15)},
        vlm_fn=lambda p, q=None: {"status": "model_missing",
                                  "card": {"model": "qwen2.5vl:7b",
                                           "download_gb": 6.0}})
    assert block and "Total" in block
    assert "vision_read_image" in block
    # Bina attachment ke koi block nahi (aam chat byte-identical):
    assert chat_link.attachment_context(s, "hello") == ""


# ---- frontend link: bytes asal me bheje jate hain -----------------------

def test_frontend_sends_image_bytes_not_just_a_note():
    app = (ROOT / "frontend/src/App.tsx").read_text()
    assert "cannot see images yet" not in app
    assert "chatImageUpload" in app
    client = (ROOT / "frontend/src/api/client.ts").read_text()
    assert "/api/chat/image-attachment" in client
    api = (ROOT / "backend/ora_dot/api/__init__.py").read_text()
    assert "/api/chat/image-attachment" in api
    agent = (ROOT / "backend/ora_dot/agent.py").read_text()
    assert "attachment_context" in agent
