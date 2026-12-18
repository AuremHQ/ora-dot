"""Autonomy Pack wiring follow-up — A0/A1/A3/A4 ek jagah.

- A3 LaneConfig ab A0 settings se banta hai (mode + caps + kill).
- A1 auto-save aur A3 merge ek hi ledger file share karte hain.
- A1 tool call-site: artifact bane to ``save_tool_artifact`` —
  personal/chat hamesha gated, flags OFF par kuch save nahi.
- A4 deploy caller: config A0 se, token vault broker callable se
  (sirf canary header me), digest lines ledger me.
- §6 daily digest base: auto-ops + breaker + undo-window +
  evidence-tier label.

Flags OFF / SEMI hi rehta hai — AUTO sirf A5 soak ke baad.
Secrets kahin store/log nahi hote.
"""
from __future__ import annotations

import time
import urllib.error
import urllib.request
from pathlib import Path

from . import autonomy
from .autonomy_deploy import (
    Canary,
    CircuitBreaker,
    DeployConfig,
    DeployLane,
    DeployPlan,
    HttpResponse,
)
from .autonomy_merge import LaneConfig, MergeLedger
from .autonomy_save import ARTIFACT_KINDS, PERSONAL_KINDS, AutoSaveLane

LEDGER_NAME = "autonomy-ledger.jsonl"


def lane_config(db) -> LaneConfig:
    """A3 config = A0 settings (ek hi sach)."""
    s = autonomy.get_settings(db)
    caps = s["caps"]
    return LaneConfig(
        enabled=bool(s["lanes_enabled"]) and not s["kill_switch"],
        mode=s["mode"],
        daily_cap=caps["daily_merge_cap"],
        safe_cap_lines=caps["safe_diff_cap_lines"],
        code_cap_lines=caps["code_diff_cap_lines"],
        code_cap_files=caps["code_diff_cap_files"],
    )


def shared_lanes(db, root) -> tuple[AutoSaveLane, MergeLedger]:
    """A1 + A3 ek hi ledger file par — digest ek jagah se banta hai."""
    root = Path(root)
    save_lane = AutoSaveLane(
        root, kill_switch=lambda: autonomy.get_settings(db)["kill_switch"])
    return save_lane, MergeLedger(root / LEDGER_NAME)


def save_tool_artifact(db, root, task_id: str, name: str,
                       content, *, kind: str) -> dict:
    """Tool call-site hook: artifact auto-save, baaki gated.

    Personal/chat kabhi auto-save nahi (approval/chat-only).
    Lanes band (flags OFF / kill-switch) to saaf skipped report —
    chhupa save bhi nahi, jhootha 'saved' bhi nahi.
    """
    if kind in PERSONAL_KINDS or kind == "chat_reply":
        return {"saved": False, "gated": True,
                "reason": f"{kind} is gated — approval/chat-only flow"}
    if kind not in ARTIFACT_KINDS:
        return {"saved": False, "gated": True,
                "reason": f"unknown artifact kind: {kind}"}
    if not autonomy.lane_allowed(db):
        return {"saved": False, "gated": False,
                "reason": "autonomy lanes flag OFF / kill-switch — "
                          "auto-save only after the soak"}
    save_lane, _ = shared_lanes(db, root)
    entry = save_lane.save_artifact(task_id, name, content, kind=kind)
    return {"saved": True, "gated": False, "entry": entry}


def desktop_token_provider(data_dir):
    """Vault join: canary token = per-install desktop token.

    Har call par access.py se fresh padhta hai (rotation ke baad
    purana token kabhi nahi jata). Token sirf return hota hai —
    yahan store/log nahi hota; canary use sirf Authorization
    header me dalta hai.
    """
    from . import access

    root = Path(data_dir)
    return lambda: access.get_or_create_desktop_token(root)


def loopback_transport(port: int = 8898, timeout: float = 10.0):
    """Canary ka asal HTTP transport: sirf 127.0.0.1, timeout ke saath.

    HTTP error status (401/5xx) response hai, exception nahi —
    canary use ALIVE/DEAD signal me badalta hai. Refused/timeout
    OSError uthata hai = DEAD signal (two-signal contract).
    """
    def transport(method, path, headers):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", method=method,
            headers=dict(headers or {}))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return HttpResponse(
                    resp.status,
                    resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            return HttpResponse(
                e.code, e.read().decode("utf-8", "replace"))
        except urllib.error.URLError as e:
            raise OSError(str(e.reason)) from e

    return transport


def run_deploy(db, root, *, name: str, rollback_tag: str, deploy,
               revert, token_provider=None, transport=None,
               steps=(), data_dir=None, port: int = 8898):
    """A4 caller: config A0 se, token broker callable se.

    Flag OFF par deploy/canary kuch nahi chalta. Token sirf canary
    ke Authorization header me jata hai — digest/ledger me nahi.
    token_provider na mile to data_dir se desktop-token provider
    banta hai; transport na mile to loopback transport — dono
    bina diye canary kabhi PASS nahi kar sakta tha (L2 401).
    """
    root = Path(root)
    s = autonomy.get_settings(db)
    config = DeployConfig(
        enabled=bool(s["lanes_enabled"]) and not s["kill_switch"],
        mode=s["mode"])
    if token_provider is None and data_dir is not None:
        token_provider = desktop_token_provider(data_dir)
    if transport is None:
        transport = loopback_transport(port=port)
    canary = Canary(transport, token_provider=token_provider)
    breaker = CircuitBreaker(root / "autonomy-breaker.json")
    lane = DeployLane(config, canary, breaker,
                      root / "autonomy-deploy-state.json")
    result = lane.deploy(DeployPlan(name=name, rollback_tag=rollback_tag,
                                    deploy=deploy, revert=revert,
                                    steps=list(steps)))
    _, ledger = shared_lanes(db, root)
    ledger.append({"op": "auto-deploy", "name": name,
                   "status": result.status, "time": time.time(),
                   "digest": result.digest})
    return result


def daily_digest(db, root) -> dict:
    """§6 digest base: auto-ops, breaker state, undo-window items,
    evidence-tier label ke saath. Chup-chaap auto banned — yehi
    wo surface hai jahan sab dikhta hai."""
    root = Path(root)
    s = autonomy.get_settings(db)
    _save_lane, ledger = shared_lanes(db, root)
    entries = ledger.entries()
    lines = []
    for e in entries:
        label = e.get("evidence_label") or e.get("evidence_tier") or ""
        lines.append(f"{e.get('op', '?')}"
                     + (f" [{label}]" if label else ""))
    undo_items = [
        {"name": e.get("name"), "undo_ref": e.get("undo_ref"),
         "time": e.get("time")}
        for e in entries if e.get("op") == "auto-save"]
    return {
        "mode": s["mode"],
        "lanes_enabled": s["lanes_enabled"],
        "kill_switch": s["kill_switch"],
        "auto_ops": len(entries),
        "merges_today": ledger.merges_today(),
        "breaker": {"reverts_24h": ledger.reverts_last_24h()},
        "undo_window": {"hours": s["caps"]["undo_window_hours"],
                        "items": undo_items},
        "lines": lines,
    }
