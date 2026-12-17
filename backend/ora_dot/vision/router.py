"""Vision router: OCR first, VLM second, forge last (Teji S2).

Har image par pehle OCR probe chalta hai (free, local): dense text
mila to wahi jawab hai. Sparse/no text ya scene question par VLM
describe karta hai. OCR engine na ho to VLM/download-card route;
VLM model na ho to download card — kuch download nahi hota bina
approval ke. Forge is router ka kaam nahi; caller sirf tab forge
karta hai jab dono route asal me fail hon.
"""
from pathlib import Path

from . import ocr as _ocr
from . import vlm as _vlm

_TEXT_HINTS = {"text", "screenshot", "document", "doc", "invoice",
               "receipt", "scan", "form"}
_SCENE_HINTS = {"scene", "photo", "picture", "image", "describe"}
_TEXT_NAME_HINTS = ("screenshot", "invoice", "receipt", "document",
                    "scan", "form", "bill")
_SCENE_NAME_HINTS = ("photo", "img_", "dsc", "camera")
# >= this many recognized words = text image in auto mode
DENSE_WORDS = 12


def classify(image_path, hint=None) -> str:
    """Return 'ocr', 'vlm' or 'auto' — hint sirf tie-break hai,
    OCR probe phir bhi pehle chalta hai."""
    h = (hint or "").strip().lower()
    if h in _TEXT_HINTS:
        return "ocr"
    if h in _SCENE_HINTS:
        return "vlm"
    name = Path(image_path).name.lower()
    if any(k in name for k in _TEXT_NAME_HINTS):
        return "ocr"
    if any(k in name for k in _SCENE_NAME_HINTS):
        return "vlm"
    return "auto"


def route(image_path, hint=None, question=None, ocr_fn=None,
          vlm_fn=None) -> dict:
    ocr_fn = ocr_fn or _ocr.read_text
    vlm_fn = vlm_fn or (lambda p, q=None: _vlm.describe(p, question=q))
    kind = classify(image_path, hint)
    # OCR FIRST — har route par. Photo par bhi pehle text probe,
    # taaki screenshot/photo naam galat ho to bhi text na chhoote.
    probe = ocr_fn(image_path)
    ocr_text = str(probe.get("text") or "") if isinstance(probe, dict) else ""
    dense = (probe.get("status") == "ok"
             and len(ocr_text.split()) >= DENSE_WORDS)
    if kind == "ocr" or dense:
        return {"route": "ocr", **probe}
    # Sparse text / scene: VLM second. OCR text saath rakho taaki
    # model ko dono saboot milen aur audit route saaf dikhe.
    result = vlm_fn(image_path, question)
    out = {"route": "vlm", **result}
    if ocr_text:
        out["ocr_text"] = ocr_text
        out["ocr_engine"] = probe.get("engine", "")
    if probe.get("status") == "engine_missing":
        out["ocr_status"] = "engine_missing"
    return out
