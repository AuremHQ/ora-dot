"""F2b VLM skill: scene / photo image -> description (Darja 1, low).

Runs on the local Ollama (localhost:11434, same as the rest of Dot).
NOTHING is downloaded by this module: if the model is not already in
Ollama, describe() returns a download card (model, size, time,
approval) and request_download() refuses without explicit approval.
Sizes are approximate Ollama library figures, to re-check on the card
at approval time; VRAM is Q4 weights + small-context KV cache.
"""
import base64
from pathlib import Path

OLLAMA_URL = "http://localhost:11434"

# qwen2.5vl:7b Q4: ~6.0 GB download, ~5.9 GB VRAM at small context —
# fits an 8 GB card alone, but NOT next to Dot's big default model;
# Ollama will unload/swap. moondream: ~1.7 GB, weaker, always fits.
MODELS = {
    "qwen2.5vl:7b": {"download_gb": 6.0, "vram_gb": 6.5,
                     "note": "best quality, fits 8 GB VRAM alone"},
    "moondream": {"download_gb": 1.7, "vram_gb": 2.0,
                  "note": "small fallback, weaker descriptions"},
}
DEFAULT_MODEL = "qwen2.5vl:7b"


def _est_minutes(gb: float) -> dict:
    # minutes at 25 / 50 / 100 Mbps, rounded up-ish
    return {f"{mbps}mbps": round(gb * 8000 / mbps / 60, 1)
            for mbps in (25, 50, 100)}


def download_card(model: str = DEFAULT_MODEL) -> dict:
    info = MODELS[model]
    return {
        "kind": "model_download",
        "model": model,
        "download_gb": info["download_gb"],
        "vram_gb": info["vram_gb"],
        "est_minutes": _est_minutes(info["download_gb"]),
        "requires_approval": True,
        "action": (f"Model {model} is not on this PC. Download is "
                   f"~{info['download_gb']} GB ({info['note']}). "
                   "Nothing downloads without Teji's GO."),
    }


def _default_get(url, **kw):
    import httpx
    return httpx.get(url, timeout=10, **kw)


def _default_post(url, json=None, **kw):
    import httpx
    return httpx.post(url, json=json, timeout=300, **kw)


def model_present(model=DEFAULT_MODEL, http_get=None) -> bool:
    get = http_get or _default_get
    resp = get(f"{OLLAMA_URL}/api/tags")
    resp.raise_for_status()
    names = [m.get("name", "") for m in resp.json().get("models", [])]
    return any(n == model or n.startswith(model + ":") for n in names)


def describe(image_path, question=None, model=DEFAULT_MODEL,
             http_get=None, http_post=None) -> dict:
    path = Path(image_path)
    if not path.is_file():
        return {"status": "error", "error": f"image not found: {path}"}
    try:
        present = model_present(model, http_get=http_get)
    except Exception as exc:  # noqa: BLE001 - any Ollama/HTTP failure -> card
        return {"status": "error",
                "error": f"local Ollama unreachable: {exc}",
                "card": download_card(model)}
    if not present:
        return {"status": "model_missing", "card": download_card(model)}
    post = http_post or _default_post
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": question or "Describe this image in detail.",
            "images": [base64.b64encode(path.read_bytes()).decode()],
        }],
        "stream": False,
    }
    resp = post(f"{OLLAMA_URL}/api/chat", json=payload)
    resp.raise_for_status()
    text = resp.json().get("message", {}).get("content", "").strip()
    return {"status": "ok", "description": text, "model": model}


def request_download(model=DEFAULT_MODEL, approved=False,
                     http_post=None) -> dict:
    """Pull is gated: no approval, no download — ever."""
    if not approved:
        return {"status": "refused",
                "reason": "download needs explicit approval (Teji GO)",
                "card": download_card(model)}
    post = http_post or _default_post
    resp = post(f"{OLLAMA_URL}/api/pull",
                json={"name": model, "stream": False})
    resp.raise_for_status()
    return {"status": "ok", "model": model,
            "detail": resp.json().get("status", "")}
