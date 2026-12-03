"""Fixed-seed run records + machine fingerprint (contract v1 §10).

Every benchmark run records its fixed seed and its model digest next to
its raw results, so any scorecard row can be reproduced from the raw
file. Secrets are redacted BEFORE anything is written to disk (§3.4:
secrets never land in logs, responses or exports) and task text is
written as plain JSON data — it never reaches a shell (§3.4 rule 1).
"""

import datetime
import hashlib
import json
import platform as _platform
import re
import socket
import uuid
from pathlib import Path

# Secret shapes redacted before storage. The full secret value is never
# written; only the marker "[REDACTED]" survives.
_SECRET_PATTERNS = [
    # sk-live-... / sk-proj-... / sk-ant-... style API keys
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "[REDACTED]"),
    # GitHub tokens
    (re.compile(r"ghp_[A-Za-z0-9]{20,}"), "[REDACTED]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "[REDACTED]"),
    # AWS access keys
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED]"),
    # "api_key": "value" / "secret=..." style assignments (value redacted)
    (
        re.compile(
            r"(?i)\b(api[_-]?key|secret|token|password|passwd)\b"
            r"\s*[:=]\s*['\"]?\S+"
        ),
        lambda m: f"{m.group(1)}=[REDACTED]",
    ),
]


def _redact_text(text):
    for pattern, replacement in _SECRET_PATTERNS:
        if callable(replacement):
            text = pattern.sub(replacement, text)
        else:
            text = pattern.sub(replacement, text)
    return text


def _redact(obj):
    """Recursively redact secret values from results before storage."""
    if isinstance(obj, str):
        return _redact_text(obj)
    if isinstance(obj, dict):
        return {key: _redact(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_redact(item) for item in obj]
    return obj


def _validate_seed(seed):
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError(f"seed must be an integer, got {seed!r}")  # noqa: TRY004 — contract requires ValueError for a bad seed
    if seed < 0:
        raise ValueError(f"seed must not be negative, got {seed}")


def _validate_digest(model_digest):
    if not isinstance(model_digest, str) or not model_digest:
        raise ValueError("model_digest must be a non-empty string")


def _validate_benchmark(benchmark):
    if not isinstance(benchmark, str) or not benchmark:
        raise ValueError("benchmark must be a non-empty string")


def machine_fingerprint():
    """Stable fingerprint of this machine: hostname, machine id, platform.

    Stable across calls on the same machine; the machine id comes from
    /etc/machine-id when present, else a hash of hostname + MAC.
    """
    machine_id = ""
    try:
        machine_id = Path("/etc/machine-id").read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        machine_id = ""
    if not machine_id:
        seed = f"{socket.gethostname()}-{uuid.getnode()}"
        machine_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
    return {
        "hostname": socket.gethostname(),
        "machine_id": machine_id,
        "platform": _platform.platform(),
    }


def _safe_name(text):
    return re.sub(r"[^A-Za-z0-9_.\-]+", "_", str(text))[:64] or "run"


def record_run(*, benchmark, seed, model_digest, results, raw_dir):
    """Record one benchmark run as a raw JSON file; return its Path.

    Raises ValueError on a missing/None/empty/negative seed or digest.
    The record always carries benchmark, seed, model_digest and date,
    plus the (secret-redacted) results. Task text is stored as data
    only — nothing here ever reaches a shell.
    """
    _validate_benchmark(benchmark)
    _validate_seed(seed)
    _validate_digest(model_digest)
    if raw_dir is None:
        raise ValueError("raw_dir is required")
    raw_dir = Path(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)

    record = {
        "benchmark": benchmark,
        "seed": seed,
        "model_digest": model_digest,
        "date": datetime.date.today().isoformat(),
        "machine": machine_fingerprint(),
        "results": _redact(results if results is not None else {}),
    }
    base = f"{_safe_name(benchmark)}-{seed}-{_safe_name(model_digest)}"
    path = raw_dir / f"{base}.json"
    counter = 2
    while path.exists():
        path = raw_dir / f"{base}-{counter}.json"
        counter += 1
    path.write_text(
        json.dumps(record, indent=2, sort_keys=True), encoding="utf-8"
    )
    return path
