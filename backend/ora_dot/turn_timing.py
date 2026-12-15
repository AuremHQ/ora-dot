"""Where does a slow turn spend its time? (Dec 15 2026)

Dot's first token took 103 s on a real PC. Before anyone optimises, we
measure. Every model call writes ONE content-free record to
``turn-timing.jsonl`` in Dot's data folder: how long the history load,
the tokenizer, the prompt build and the model lookup took, then the
first token and the total, plus Ollama's own numbers (model load,
prompt evaluation, generation). Only numbers, the model name and an
error class are stored, never a message, a path or a reply.

``describe()`` turns a record into one readable line and names the
biggest part; ``summarize()`` averages the recent records.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import time
from collections.abc import Iterator
from pathlib import Path

FILE = "turn-timing.jsonl"
MAX_BYTES = 1_000_000

_NS_FIELDS = {
    "load_duration": "model_load_ms",
    "prompt_eval_duration": "prompt_eval_ms",
    "eval_duration": "generation_ms",
}
_COUNT_FIELDS = {
    "prompt_eval_count": "prompt_tokens",
    "eval_count": "generated_tokens",
}
_NUMERIC = (
    "first_token_ms", "total_ms", "history_ms", "tokenizer_ms",
    "prompt_build_ms", "resolve_model_ms", "pre_model_ms",
    "model_load_ms", "prompt_eval_ms", "generation_ms",
    "prompt_tokens", "generated_tokens", "messages", "prompt_chars", "call",
)
# (field, label) in the order a turn actually spends time.
_PARTS = (
    ("history_ms", "history load"),
    ("tokenizer_ms", "tokenizer"),
    ("prompt_build_ms", "prompt build"),
    ("resolve_model_ms", "model lookup"),
    ("model_load_ms", "model load"),
    ("prompt_eval_ms", "prompt eval"),
    ("generation_ms", "generation"),
)

_turn: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "ora_dot_turn_timing", default=None)


def begin_turn(enabled: bool = True) -> None:
    """Start timing a turn. ``enabled=False`` (a temporary chat, which
    promises that nothing is written) keeps the clock but records
    nothing to disk."""
    _turn.set({"t0": time.monotonic(), "calls": 0, "enabled": enabled})


def allowed() -> bool:
    ctx = _turn.get()
    return ctx is None or bool(ctx.get("enabled", True))


def note(key: str, ms: float) -> None:
    """Add ``ms`` to this turn's ``key`` (no-op outside a turn)."""
    ctx = _turn.get()
    if ctx is not None:
        ctx[key] = round(ctx.get(key, 0.0) + float(ms), 1)


@contextlib.contextmanager
def timed(key: str) -> Iterator[None]:
    t = time.monotonic()
    try:
        yield
    finally:
        note(key, (time.monotonic() - t) * 1000)


def next_call() -> dict:
    """Turn-level numbers for the call about to start."""
    ctx = _turn.get()
    if ctx is None:
        return {}
    ctx["calls"] += 1
    out = {k: v for k, v in ctx.items() if k.endswith("_ms")}
    if ctx["calls"] == 1:
        out["pre_model_ms"] = round((time.monotonic() - ctx["t0"]) * 1000, 1)
    out["call"] = ctx["calls"]
    return out


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v >= 0 else None


def ollama_stats_ms(stats) -> dict:
    """Ollama's final-chunk stats (nanoseconds) as milliseconds.
    Missing or garbage values become 0, never an error."""
    out: dict = {}
    src = stats if isinstance(stats, dict) else {}
    for k, name in _NS_FIELDS.items():
        out[name] = round((_num(src.get(k)) or 0.0) / 1_000_000, 1)
    for k, name in _COUNT_FIELDS.items():
        out[name] = int(_num(src.get(k)) or 0)
    return out


def _clean(rec: dict) -> dict:
    out: dict = {"ts": round(time.time(), 3)}
    for k in _NUMERIC:
        n = _num(rec.get(k))
        if n is not None:
            out[k] = int(n) if float(n).is_integer() else round(n, 1)
    if isinstance(rec.get("ok"), bool):
        out["ok"] = rec["ok"]
    for k in ("model", "error_type"):
        v = rec.get(k)
        if isinstance(v, str) and v:
            out[k] = v[:80]
    return out


def write_record(data_dir, rec: dict) -> None:
    """Append one record; rotate at MAX_BYTES (one backup kept).
    Best effort: timing must never break a chat turn."""
    try:
        d = Path(data_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / FILE
        if path.exists() and path.stat().st_size >= MAX_BYTES:
            path.replace(d / (FILE + ".1"))
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(_clean(rec), separators=(",", ":")) + "\n")
    except (OSError, TypeError, ValueError):
        return


def _secs(ms) -> str:
    return f"{(_num(ms) or 0.0) / 1000:.1f}s"


def describe(rec: dict) -> str:
    """One line: the parts of a model call, biggest named last."""
    bits = [f"first token {_secs(rec.get('first_token_ms'))}",
            f"total {_secs(rec.get('total_ms'))}"]
    parts = [(label, _num(rec.get(f)) or 0.0) for f, label in _PARTS
             if _num(rec.get(f))]
    for label, ms in parts:
        bits.append(f"{label} {_secs(ms)}")
    if _num(rec.get("prompt_tokens")):
        bits.append(f"{int(rec['prompt_tokens'])} prompt tokens")
    if parts:
        label, ms = max(parts, key=lambda p: p[1])
        # Only name a culprit when it is a real share of the call.
        if ms >= 0.1 * (_num(rec.get("total_ms")) or 0.0):
            bits.append("biggest: " + label)
    return " | ".join(bits)


def summarize(data_dir, n: int = 50) -> dict:
    """Average of the last ``n`` records and the biggest part."""
    path = Path(data_dir) / FILE
    rows: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines()[-n:]:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    avg: dict = {}
    for f in ("first_token_ms", "total_ms", *(p[0] for p in _PARTS)):
        vals = [n for n in (_num(r.get(f)) for r in rows) if n is not None]
        avg[f] = round(sum(vals) / len(vals), 1) if vals else 0.0
    parts = [(label, avg[f]) for f, label in _PARTS if avg[f]]
    return {"count": len(rows), "avg_ms": avg,
            "biggest": max(parts, key=lambda p: p[1])[0] if parts else None}
