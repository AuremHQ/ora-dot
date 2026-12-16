"""Vision router: text image -> OCR, scene image -> VLM (Darja 1).

Explicit hint wins. Auto mode probes OCR first (free, instant): dense
recognized text means a document/screenshot, so OCR result is the
answer; sparse/no text means a scene, so it falls through to the VLM.
If OCR has no engine, auto mode goes straight to the VLM path (which
itself returns a download card when the model is missing).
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
    """Return 'ocr', 'vlm' or 'auto'."""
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
    if kind == "ocr":
        return {"route": "ocr", **ocr_fn(image_path)}
    if kind == "vlm":
        return {"route": "vlm", **vlm_fn(image_path, question)}
    probe = ocr_fn(image_path)
    if probe.get("status") == "ok" and \
            len(probe.get("text", "").split()) >= DENSE_WORDS:
        return {"route": "ocr", **probe}
    return {"route": "vlm", **vlm_fn(image_path, question)}
