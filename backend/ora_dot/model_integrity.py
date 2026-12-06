"""Model file integrity (v2 item 9.10).

A tampered model file must refuse to load. Ollama owns the model
files on disk; Dot verifies them through Ollama's own manifest
digest: GET /api/tags lists every local model with a "digest"
(sha256 of the manifest). Dot pins that digest once — the user pins
the model they trust — and checks it again before every load. A
digest that no longer matches means the files changed under Dot, so
the load is refused with a plain error instead of running a model
nobody verified.

Rules:
- No pin recorded -> no check, the model loads as before. Pinning is
  the user's explicit act (POST /api/models/{name}/pin); Dot never
  pins silently, so an unpinned model is never blocked by surprise.
- Pin present + digest matches -> loads, verified.
- Pin present + digest differs -> REFUSED: OllamaError, the model is
  not used for this turn, and the failure is audit-logged.
- Pin present + Ollama reports no digest for the model -> refused
  too (a model Dot cannot verify is not loaded on a pin's say-so).
- The pin store is a JSON file in the data dir
  (<data_dir>/model-integrity.json, 0600 where the platform allows),
  next to the vault key — not in the database, so a database problem
  can never weaken it. Pins are keyed by exact model name.
"""

import json
import os
from pathlib import Path

import httpx

from .config import Settings

REGISTRY_FILENAME = "model-integrity.json"


def _registry_path(settings: Settings) -> Path:
    return Path(settings.data_dir) / REGISTRY_FILENAME


def _read_registry(settings: Settings) -> dict:
    path = _registry_path(settings)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_registry(settings: Settings, data: dict) -> None:
    path = _registry_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True),
                   encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _digest_of(adapter, name: str) -> str | None:
    """The manifest digest Ollama reports for one model, or None when
    Ollama does not list it / reports no digest."""
    try:
        models = adapter.list_models()
    except (httpx.HTTPError, ValueError):
        return None
    for m in models or []:
        if not isinstance(m, dict):
            continue
        if str(m.get("name", "")).startswith(name):
            digest = m.get("digest")
            return str(digest) if digest else None
    return None


def pin_model(settings: Settings, adapter, name: str) -> dict:
    """Pin the digest Ollama currently reports for ``name``. An
    adapter that cannot list model digests (a test double, a future
    non-Ollama backend) cannot pin — that is an honest refusal, not
    a crash, and the model loads unpinned as before."""
    list_models = getattr(adapter, "list_models", None)
    if list_models is None:
        return {"ok": False,
                "error": "this adapter cannot list model digests, "
                         "so nothing can be pinned"}
    """Record the digest Ollama currently reports for this model as
    the trusted one. Returns {"ok", "model", "digest"} or an error."""
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "model name must not be empty"}
    digest = _digest_of(adapter, name)
    if digest is None:
        return {"ok": False,
                "error": f"cannot pin {name}: Ollama reports no digest "
                         "for it (model missing or Ollama unreachable)"}
    from . import audit
    data = _read_registry(settings)
    data[name] = {"sha256": digest, "pinned_at": audit.now_iso(),
                  "pinned_by": "user"}
    _write_registry(settings, data)
    return {"ok": True, "model": name, "digest": digest}


def unpin_model(settings: Settings, name: str) -> dict:
    data = _read_registry(settings)
    data.pop((name or "").strip(), None)
    _write_registry(settings, data)
    return {"ok": True, "model": name}


def get_pin(settings: Settings, name: str) -> dict | None:
    return _read_registry(settings).get((name or "").strip())


def list_pins(settings: Settings) -> list[dict]:
    data = _read_registry(settings)
    return [{"model": name, **pin} for name, pin in sorted(data.items())]


def verify_model(settings: Settings, adapter, name: str) -> dict:
    """Check one model against its pin. Always returns a dict:
    {"ok", "model", "verified", "expected", "actual", "reason"}.
    ok False means: do NOT load this model."""
    name = (name or "").strip()
    pin = get_pin(settings, name)
    if pin is None:
        return {"ok": True, "model": name, "verified": False,
                "expected": None, "actual": None,
                "reason": "no pin recorded — model not verified"}
    expected = pin.get("sha256")
    actual = _digest_of(adapter, name)
    if actual is None:
        return {"ok": False, "model": name, "verified": False,
                "expected": expected, "actual": None,
                "reason": "Ollama reports no digest for this model — "
                          "refusing to load an unverifiable model"}
    if actual != expected:
        return {"ok": False, "model": name, "verified": False,
                "expected": expected, "actual": actual,
                "reason": "digest mismatch — the model files changed "
                          "since they were pinned; refusing to load a "
                          "possibly tampered model"}
    return {"ok": True, "model": name, "verified": True,
            "expected": expected, "actual": actual,
            "reason": "digest matches the pin"}


def require_verified(settings: Settings, adapter, name: str) -> dict:
    """Verify before load. Returns the verify dict when the model may
    load; raises OllamaError (imported lazily to avoid a cycle) when
    it must not."""
    from .models import OllamaError
    result = verify_model(settings, adapter, name)
    if not result["ok"]:
        raise OllamaError(
            f"model integrity check failed for {name}: {result['reason']}")
    return result
