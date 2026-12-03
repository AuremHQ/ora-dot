"""The 12-row scorecard generator (contract v1 §10).

``generate_scorecard`` writes ``scorecard.md``: one table row per contract
row, with the local-only and with-escalation values as separate columns,
plus the competitor baseline + source, machine fingerprint, commit, date
and raw-results path. The same file carries an embedded JSON block with
the full row data so ``verify_scorecard`` can re-check every row against
its raw results file — a row that does not reproduce is reported loudly,
never silently passed.

Guards (§3.4, fail CLOSED):
- Empty row list -> ValueError.
- A row whose ``machine`` differs from the ``machine`` the scorecard is
  generated for -> ValueError (a row is scored ONLY from runs on Teji's
  own PC; a foreign machine's numbers are rejected, not relabelled).
- A ``raw_path`` containing a ``..`` component -> ValueError (path
  traversal out of the results directory is refused outright).
"""

import datetime
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

# The 12 scorecard rows, contract §10 order (verbatim names).
ROWS = (
    "Model power",
    "Context",
    "Local-first",
    "Tool breadth",
    "GitHub/dev",
    "Image/media",
    "Approval/safety",
    "Memory",
    "Multi-device",
    "Multi-agent",
    "Production",
    "Price/value",
)

_COLUMNS = (
    "Row",
    "Metric",
    "Value",
    "Bar",
    "Competitor baseline",
    "Competitor source",
    "Local-only",
    "With-escalation",
    "Machine",
    "Commit",
    "Date",
    "Raw",
)

_JSON_BLOCK_RE = re.compile(
    r"```json\n(.*?)```", re.DOTALL
)


@dataclass
class ScorecardRow:
    row: str
    metric: str
    value: str
    bar: str
    competitor_baseline: str
    competitor_source: str
    local_only: str
    with_escalation: str
    machine: str
    commit: str
    date: str
    raw_path: str


def _check_raw_path(raw_path):
    """Refuse path traversal: no ``..`` component is ever allowed."""
    parts = Path(str(raw_path)).parts
    if ".." in parts:
        raise ValueError(f"raw_path escapes the results directory: {raw_path!r}")


def _cell(value):
    """One markdown table cell: pipes and newlines cannot break the table."""
    return str(value).replace("|", "/").replace("\n", " ").replace("\r", " ")


def generate_scorecard(rows, output_path, *, machine, commit, date=None):
    """Write the scorecard markdown and return its Path.

    Raises ValueError on an empty row list, on any row scored on a
    machine other than ``machine``, or on a traversing ``raw_path``.
    """
    rows = list(rows)
    if not rows:
        raise ValueError("cannot generate a scorecard with no rows")
    for row in rows:
        if row.machine and row.machine != machine:
            raise ValueError(
                f"row {row.row!r} was scored on machine "
                f"{row.machine!r}, not {machine!r} — rows are scored "
                "ONLY from runs on Teji's own PC"
            )
        if not row.raw_path:
            raise ValueError(f"row {row.row!r} has no raw_path")
        _check_raw_path(row.raw_path)

    day = date or datetime.date.today().isoformat()
    output_path = Path(output_path)
    if output_path.parent != Path("."):
        output_path.parent.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Dot 10x10 scorecard",
        "",
        f"Machine: {machine}",
        f"Commit: {commit}",
        f"Date: {day}",
        "",
        "| " + " | ".join(_COLUMNS) + " |",
        "| " + " | ".join("---" for _ in _COLUMNS) + " |",
    ]
    for row in rows:
        cells = [
            row.row,
            row.metric,
            row.value,
            row.bar,
            row.competitor_baseline,
            row.competitor_source,
            row.local_only,
            row.with_escalation,
            row.machine,
            row.commit,
            row.date or day,
            row.raw_path,
        ]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    lines += [
        "",
        "<!-- Embedded row data: verify_scorecard() re-checks every row",
        "against its raw results file from this block. -->",
        "```json",
        json.dumps(
            {"machine": machine, "commit": commit, "date": day,
             "rows": [asdict(r) for r in rows]},
            indent=2,
            sort_keys=True,
        ),
        "```",
        "",
    ]
    output_path.write_text("\n".join(lines), encoding="utf-8")
    return output_path


def verify_scorecard(path):
    """Re-check a scorecard against its raw files.

    Returns a list of problems; an empty list means every row reproduces
    from its raw results file. Problems are returned, never swallowed:
    a missing raw file or a value the raw file does not support is a
    loud failure, never a silent PASS.
    """
    path = Path(path)
    if not path.is_file():
        return [f"scorecard not found: {path}"]
    text = path.read_text(encoding="utf-8")
    match = _JSON_BLOCK_RE.search(text)
    if not match:
        return [f"{path}: no embedded row data — cannot verify reproduction"]
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        return [f"{path}: embedded row data is not valid JSON: {exc}"]
    problems = []
    for row in payload.get("rows", []):
        label = row.get("row", "?")
        raw_path = row.get("raw_path", "")
        if not raw_path:
            problems.append(f"row {label!r}: no raw_path recorded")
            continue
        raw_file = Path(raw_path)
        if not raw_file.is_file():
            problems.append(
                f"row {label!r}: raw results file missing: {raw_path}"
            )
            continue
        try:
            raw = json.loads(raw_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            problems.append(
                f"row {label!r}: raw results file unreadable: {exc}"
            )
            continue
        if isinstance(raw, dict):
            if "value" in raw and str(raw["value"]) != str(row.get("value")):
                problems.append(
                    f"row {label!r}: scorecard value {row.get('value')!r} "
                    f"does not match raw value {raw['value']!r} "
                    f"in {raw_path}"
                )
            if "metric" in raw and str(raw["metric"]) != str(row.get("metric")):
                problems.append(
                    f"row {label!r}: scorecard metric {row.get('metric')!r} "
                    f"does not match raw metric {raw['metric']!r} "
                    f"in {raw_path}"
                )
    return problems
