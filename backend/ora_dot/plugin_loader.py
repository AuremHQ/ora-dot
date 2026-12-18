"""Skills / Plugins loader (Phase 2, v2 spec section 5B) with the
SkillSpector scan gate.

Teji's hard rule: NO skill loads without a clean SkillSpector scan.
The gate is fail-closed:

- A scan reporting any **critical** or **high** finding blocks the
  install — the skill is refused, nothing is copied, and the refusal
  (score + findings) is recorded in the plugin registry and the audit
  log so the user can see exactly why.
- Medium / low findings do NOT block, but are shown with the score.
- If the scanner is missing, the scan errors, or the report cannot
  be read, the install is refused too — an unscanned skill never
  loads. The user can re-scan after fixing the finding, or Teji can
  explicitly accept a finding (that acceptance path is a chat
  decision, not something this loader invents on its own).

Scans run static-only (``--no-llm``): no keys needed, no skill
content leaves the PC. Installs are local folders only — a plugin
from GitHub is a local checkout first, scanned the same way.
Installing also needs the user's explicit approval (``approved=True``,
shown on the install card) and only ever runs on this PC (the API
enforces the local-host check, same as owner setup).

Registry: ``<data_dir>/plugins.json`` — installed plugins plus a
``refused`` list of blocked installs. Scan reports live next to the
installed plugin, or under ``<data_dir>/plugin-scans/`` for refusals.
"""

import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings

SKILLSPECTOR_BIN = Path.home() / ".local" / "bin" / "skillspector"
BLOCKING_SEVERITIES = {"critical", "high"}

_SCAN_TIMEOUT = 180


@dataclass
class ScanResult:
    """The outcome of one SkillSpector scan."""
    blocked: bool
    score: int | None = None
    severity: str | None = None
    issues: list[dict] = field(default_factory=list)
    reason: str = ""
    report_path: str | None = None

    def public(self) -> dict:
        return {
            "blocked": self.blocked,
            "score": self.score,
            "severity": self.severity,
            "reason": self.reason,
            "findings": [
                {
                    "severity": i.get("severity"),
                    "category": i.get("category"),
                    "pattern": i.get("pattern"),
                    "file": i.get("file"),
                    "line": i.get("line"),
                }
                for i in self.issues
            ],
        }


def _find_scanner() -> Path | None:
    if SKILLSPECTOR_BIN.is_file():
        return SKILLSPECTOR_BIN
    found = shutil.which("skillspector")
    return Path(found) if found else None


def scan_skill(source: Path | str, report_path: Path | str,
               binary: Path | str | None = None) -> ScanResult:
    """Scan one skill folder / file with SkillSpector (static-only).

    ``source`` is a local folder (with a SKILL.md) or a single skill
    file. The JSON report is written to ``report_path``.
    """
    source = Path(source)
    report_path = Path(report_path)
    scanner = Path(binary) if binary else _find_scanner()
    if scanner is None or not Path(scanner).is_file():
        return ScanResult(
            blocked=True,
            reason="SkillSpector scanner not found on this PC — "
                   "no skill loads unscanned",
        )
    if not source.exists():
        return ScanResult(blocked=True,
                          reason=f"skill source not found: {source}")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # No visible console for the scanner binary.
        proc = subprocess.run(
            [str(scanner), "scan", str(source), "--no-llm",
             "--format", "json", "--output", str(report_path)],
            capture_output=True, text=True, timeout=_SCAN_TIMEOUT,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return ScanResult(blocked=True,
                          reason="SkillSpector scan timed out — "
                                 "skill refused, try again")
    except Exception as e:  # noqa: BLE001 — scanner failure is a refusal
        return ScanResult(blocked=True,
                          reason=f"SkillSpector scan could not run: {e}")
    if not report_path.is_file():
        # SkillSpector 2.14 on Windows refuses --output ("Safe
        # file output is unsupported on this platform... omit
        # --output; redirect stdout"). Rerun without it and take
        # the JSON report from stdout, writing it ourselves.
        combined = (proc.stderr or "") + (proc.stdout or "")
        if "omit --output" in combined or "unsupported" in combined:
            try:
                proc2 = subprocess.run(
                    [str(scanner), "scan", str(source), "--no-llm",
                     "--format", "json"],
                    capture_output=True, text=True,
                    timeout=_SCAN_TIMEOUT, check=False,
                    creationflags=getattr(subprocess,
                                          "CREATE_NO_WINDOW", 0))
            except Exception as e:  # noqa: BLE001
                return ScanResult(
                    blocked=True,
                    reason=f"SkillSpector scan could not run: {e}")
            stdout = (proc2.stdout or "").strip()
            start = stdout.find("{")
            if start >= 0:
                try:
                    parsed = json.loads(stdout[start:])
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and "risk_assessment" in parsed:
                    report_path.write_text(
                        json.dumps(parsed), encoding="utf-8")
                    proc = proc2
        if not report_path.is_file():
            return ScanResult(
                blocked=True,
                reason="SkillSpector produced no report — skill refused "
                       f"(scanner exit {proc.returncode}: "
                       f"{(proc.stderr or proc.stdout or '')[-300:]})",
            )
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 — unreadable report is a refusal
        return ScanResult(blocked=True,
                          reason=f"scan report unreadable: {e}")
    risk = report.get("risk_assessment") or {}
    issues = report.get("issues") or []
    blocking = [i for i in issues
                if str(i.get("severity", "")).lower() in BLOCKING_SEVERITIES]
    if blocking:
        worst = min({str(i.get("severity", "")).lower()
                        for i in blocking}, key=lambda s: 0 if s == "critical" else 1)
        return ScanResult(
            blocked=True,
            score=risk.get("score"),
            severity=risk.get("severity"),
            issues=issues,
            reason=(f"scan blocked: {len(blocking)} "
                    f"{worst} finding(s) — fix them and re-scan"),
            report_path=str(report_path),
        )
    return ScanResult(
        blocked=False,
        score=risk.get("score"),
        severity=risk.get("severity"),
        issues=issues,
        reason="scan clean: no critical or high findings",
        report_path=str(report_path),
    )


def _registry_path(settings: Settings) -> Path:
    return Path(settings.data_dir) / "plugins.json"


def _load_registry(settings: Settings) -> dict:
    path = _registry_path(settings)
    if not path.is_file():
        return {"plugins": {}, "refused": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a corrupt registry starts empty
        return {"plugins": {}, "refused": []}
    if not isinstance(data, dict):
        return {"plugins": {}, "refused": []}
    data.setdefault("plugins", {})
    data.setdefault("refused", [])
    return data


def _save_registry(settings: Settings, data: dict) -> None:
    path = _registry_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _plugin_name(source: Path) -> str:
    """A safe install name from a folder or a single skill file."""
    base = source.parent.name if source.is_file() else source.name
    name = re.sub(r"[^a-z0-9_-]", "-", base.lower()).strip("-")
    return name or "plugin"


def plugins_dir(settings: Settings) -> Path:
    return Path(settings.data_dir) / "plugins"


def list_plugins(settings: Settings) -> dict:
    """Installed plugins + refused installs, for the Skills screen."""
    registry = _load_registry(settings)
    return {
        "plugins": sorted(registry["plugins"].values(),
                          key=lambda p: p["name"]),
        "refused": registry["refused"],
    }


def install_plugin(settings: Settings, source: Path | str, *,
                   approved: bool = False,
                   scan_fn=None) -> dict:
    """Install a skill/plugin from a local folder, behind the scan gate.

    ``approved`` is the user's explicit install approval (the install
    card shows the scan result first). ``scan_fn`` is an injection
    point for tests: ``scan_fn(source, report_path) -> ScanResult``.
    """
    source = Path(source)
    if not approved:
        return {"ok": False, "blocked": False,
                "error": "install needs the user's explicit approval — "
                         "show the scan result on the install card first"}
    if not source.exists():
        return {"ok": False, "blocked": False,
                "error": f"skill source not found: {source}"}
    name = _plugin_name(source)
    registry = _load_registry(settings)
    report_path = (Path(settings.data_dir) / "plugin-scans" / name
                   / "report.json")
    scan = (scan_fn(source, report_path) if scan_fn is not None
            else scan_skill(source, report_path))
    if scan.blocked:
        refusal = {
            "name": name, "source": str(source),
            "score": scan.score, "severity": scan.severity,
            "reason": scan.reason, "findings": scan.public()["findings"],
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        registry["refused"] = [r for r in registry["refused"]
                               if r.get("name") != name] + [refusal]
        _save_registry(settings, registry)
        return {"ok": False, "blocked": True, "name": name,
                "score": scan.score, "severity": scan.severity,
                "reason": scan.reason,
                "findings": scan.public()["findings"]}
    dest = plugins_dir(settings) / name
    try:
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(source, dest / source.name)
        if scan.report_path and Path(scan.report_path).is_file():
            shutil.copy2(scan.report_path, dest / "scan-report.json")
    except Exception as e:  # noqa: BLE001 — copy failure is data
        return {"ok": False, "blocked": False,
                "error": f"could not install plugin files: {e}"}
    entry = {
        "name": name, "source": str(source), "path": str(dest),
        "enabled": True, "score": scan.score,
        "severity": scan.severity,
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    registry["plugins"][name] = entry
    registry["refused"] = [r for r in registry["refused"]
                           if r.get("name") != name]
    _save_registry(settings, registry)
    return {"ok": True, "blocked": False, "plugin": entry,
            "scan": scan.public()}


def set_plugin_enabled(settings: Settings, name: str,
                       enabled: bool) -> dict:
    """Toggle one installed plugin ON/OFF (the Skills screen switch)."""
    registry = _load_registry(settings)
    entry = registry["plugins"].get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown plugin: {name}"}
    entry["enabled"] = bool(enabled)
    _save_registry(settings, registry)
    return {"ok": True, "plugin": entry}


def uninstall_plugin(settings: Settings, name: str, *,
                     confirm: bool = False,
                     confirm_again: bool = False) -> dict:
    """Uninstall a plugin. Deletes are v2 rule 4: two separate
    confirmations, both naming the plugin — one is never enough."""
    if not (confirm and confirm_again):
        return {"ok": False,
                "error": "deleting a plugin needs two confirmations — "
                         "confirm once, then confirm again ('are you sure?')"}
    registry = _load_registry(settings)
    entry = registry["plugins"].get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown plugin: {name}"}
    dest = plugins_dir(settings) / name
    try:
        if dest.exists():
            shutil.rmtree(dest)
    except Exception as e:  # noqa: BLE001 — removal failure is data
        return {"ok": False, "error": f"could not remove plugin files: {e}"}
    del registry["plugins"][name]
    _save_registry(settings, registry)
    return {"ok": True, "removed": name}
