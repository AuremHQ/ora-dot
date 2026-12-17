"""Chat image attachments -> OCR/VLM route (Teji S2, 2026-12-16).

Frontend image bytes bhejta hai; yahan validate karke scope-isolated
temp file banti hai, vision router (OCR first, VLM second) chalta
hai, phir temp file delete ho jati hai. Base64 kabhi saved message,
history ya context me nahi jata — sirf OCR text / VLM description.
Member scope alag folder hai; owner ka data member route me nahi
aata aur member ki photo owner scope me nahi jati.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import uuid
from pathlib import Path

from . import router as _router

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 5 * 1024 * 1024
_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
    (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
    (b"GIF87a", ".gif", "image/gif"),
    (b"GIF89a", ".gif", "image/gif"),
)


def _detect(data: bytes):
    for magic, ext, mime in _MAGIC:
        if data.startswith(magic):
            return ext, mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _scope_dir(settings, scope: str) -> Path:
    raw = str(scope or "owner")
    if raw == "owner":
        name = "owner"
    elif raw.startswith("member:"):
        # User id path me saaf nahi; hash scope isolation ke liye hai.
        name = "member-" + hashlib.sha256(
            raw.encode("utf-8")).hexdigest()[:16]
    else:
        name = "scope-" + hashlib.sha256(
            raw.encode("utf-8")).hexdigest()[:16]
    return Path(settings.data_dir) / "vision-chat" / name


def _hint_for(name: str, question: str) -> str | None:
    text = f"{name} {question}".lower()
    if any(w in text for w in ("screenshot", "invoice", "receipt",
                               "document", "scan", "form", "bill",
                               "text padho", "ocr")):
        return "screenshot"
    if any(w in text for w in ("photo", "camera", "describe",
                               "kya dikh", "scene")):
        return "photo"
    return None


def validate_attachments(attachments) -> list[dict]:
    """API boundary validation. Returns clean attachment dicts."""
    rows = list(attachments or [])
    if len(rows) > MAX_IMAGES:
        raise ValueError(f"at most {MAX_IMAGES} images per message")
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("image attachment must be an object")
        encoded = str(row.get("data_base64") or "")
        if encoded.startswith("data:"):
            encoded = encoded.split(",", 1)[-1]
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("image data is not valid base64") from exc
        if not data or len(data) > MAX_IMAGE_BYTES:
            raise ValueError("image must be between 1 byte and 5 MB")
        detected = _detect(data)
        if detected is None:
            raise ValueError("only PNG, JPG, GIF or WebP images")
        ext, mime = detected
        name = re.sub(r"[^A-Za-z0-9_.-]+", "-",
                      str(row.get("name") or f"image{ext}"))[:80]
        if not name.lower().endswith(ext):
            name += ext
        clean.append({"name": name, "mime_type": mime, "data": data,
                      "ext": ext})
    return clean


def process_image_attachments(settings, attachments, *, question="",
                              scope="owner", route_fn=None) -> dict:
    """Har image OCR->VLM route se guzaro. Forge sirf asal fail par.

    Returns {ok, results, context, forge_needed}. Context model ke
    liye hai; usme base64 nahi, sirf route ka asal result hai.
    """
    try:
        clean = validate_attachments(attachments)
    except ValueError as exc:
        return {"ok": False, "results": [], "context": "",
                "forge_needed": False, "error": str(exc)}
    if not clean:
        return {"ok": True, "results": [], "context": "",
                "forge_needed": False}
    route_fn = route_fn or _router.route
    folder = _scope_dir(settings, scope)
    folder.mkdir(parents=True, exist_ok=True)
    results = []
    context_parts = []
    forge_needed = False
    for item in clean:
        path = folder / f"{uuid.uuid4().hex}{item['ext']}"
        try:
            path.write_bytes(item["data"])
            result = route_fn(
                path, hint=_hint_for(item["name"], question),
                question=question or None)
            if not isinstance(result, dict):
                result = {"route": "vlm", "status": "error",
                          "error": "vision route returned no result"}
        except Exception as exc:  # noqa: BLE001 — chat kabhi na ruke
            result = {"route": "ocr", "status": "error",
                      "error": str(exc)}
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        status = str(result.get("status") or "")
        ok = status == "ok"
        # Download/engine card forge nahi hai: user approval ka
        # rasta hai. Forge sirf tab jab route asal error de aur
        # koi card bhi na ho.
        if not ok and not result.get("card"):
            forge_needed = True
        row = {
            "name": item["name"],
            "route": result.get("route", ""),
            "status": status,
            "ok": ok,
            "text": str(result.get("text") or "")[:4000],
            "description": str(result.get("description") or "")[:4000],
            "ocr_text": str(result.get("ocr_text") or "")[:4000],
            "engine": result.get("engine", ""),
            "model": result.get("model", ""),
            "card": result.get("card"),
            "error": str(result.get("error") or "")[:500],
        }
        results.append(row)
        if row["text"]:
            context_parts.append(
                f"[Image {row['name']} — OCR text]\n{row['text']}")
        if row["description"]:
            context_parts.append(
                f"[Image {row['name']} — VLM description]\n"
                f"{row['description']}")
        if row["ocr_text"] and row["ocr_text"] != row["text"]:
            context_parts.append(
                f"[Image {row['name']} — OCR probe text]\n"
                f"{row['ocr_text']}")
        if row["card"]:
            card = row["card"]
            context_parts.append(
                f"[Image {row['name']} — vision card] "
                f"{card.get('action', 'approval needed')}")
        elif not ok:
            context_parts.append(
                f"[Image {row['name']} — vision route failed] "
                f"{row['error']}")
    return {
        "ok": all(r["ok"] or r["card"] for r in results),
        "results": results,
        "context": "\n\n".join(context_parts),
        "forge_needed": forge_needed,
    }
