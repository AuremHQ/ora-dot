"""ARCH_FACTS — Dot ki architecture ka sach, live sources se generated.

Self-knowledge truth pack F1 (2026-12-17): model apne agents, skills,
tools ya connections ka andaza lagata tha. Ye module har turn ke system
prompt ke liye ek chhota blob banata hai jo SIRF live registries se
aata hai:

- bots: DB roster (``bots.list_bots``), snapshot me seed roster
- skills: ``skills.load_skills()`` registry (naam + ginti)
- tools: ``tools.TOOL_SCHEMAS`` registry; per-bot availability uske
  skills ke allowlist ka union
- connectors: ``connectors.list_connectors`` ka connected status
- approvals: ``gates.MUTATING_TOOLS`` / ``gates.READ_TOOLS``
- forge: data_dir ki state file (opt_out + active jobs)

Haath se likhi ginti ya naam yahan banned hai — sab ``len()`` aur
registry se aata hai. Committed snapshot
(``arch_facts_snapshot.txt``) code registries se banta hai; drift test
fresh generation se milata hai, registry badle to snapshot bhi badalna
padega. Blob budget ~600 tokens (har bot ke system prompt appendix).
"""

from __future__ import annotations

import json
from pathlib import Path

SNAPSHOT_PATH = Path(__file__).resolve().parent / "arch_facts_snapshot.txt"

# ~600 tokens; 4 chars/token ka hisaab. Budget se bada blob kata
# nahi jata chup chaap — test laal hota hai, registry chhoti karo ya
# wording ghatao.
MAX_BLOB_CHARS = 600 * 4


def _bot_tools(bot: dict, skill_tools: dict) -> set:
    names = bot.get("skills") or list(skill_tools)
    out: set = set()
    for name in names:
        out |= set(skill_tools.get(name) or [])
    return out


def build_arch_facts(data: dict) -> str:
    """Pure generator: data dict -> blob. Koi IO nahi, test seedha."""
    bots = list(data.get("bots") or [])
    skill_tools = dict(data.get("skills") or {})
    tools = list(data.get("tools") or [])
    default_model = str(data.get("default_model") or "")
    main_id = str(data.get("main_bot_id") or "main")
    lines = ["ARCH_FACTS (live registry se — yahi sach hai):"]
    bot_bits = []
    for bot in bots:
        skills_n = len(bot.get("skills") or list(skill_tools))
        model = (bot.get("model") or "").strip()
        model_txt = model if model else "default"
        tag = "default, " if bot.get("id") == main_id else ""
        job = (bot.get("job") or "").strip().rstrip(".")
        job = job.split(" — ")[0].split(":")[0].strip()[:44]
        bot_bits.append(
            f"{bot.get('name')} ({tag}{job}; model {model_txt}; "
            f"skills {skills_n}; tools {len(_bot_tools(bot, skill_tools))})"
        )
    lines.append(
        f"Agents (bots) kul {len(bots)} (default model "
        f"{default_model}): " + "; ".join(bot_bits) + ".")
    lines.append(
        "Bot selection sirf manual pick, start par @mention, ya "
        "default main bot. auto bot-routing NAHI hai."
    )
    lines.append(
        "Concurrency: ek active run ek time par, baki queue me — "
        "parallel agents nahi chalte."
    )
    lines.append(
        f"Skills kul {len(skill_tools)}: "
        + ", ".join(sorted(skill_tools))
        + ". ek turn ek skill."
    )
    lines.append(
        f"Tools kul {len(tools)}: " + ", ".join(tools) + ". "
        "Per-bot ginti upar (skills ke allowlist ka union); turn me "
        "sirf active skill ke tools."
    )
    conns = data.get("connectors") or []
    if conns:
        lines.append(
            "Connectors (registry status): "
            + ", ".join(
                f"{c.get('name')}={c.get('status')}" for c in conns)
            + ". Not-connected ka access claim mat karo."
        )
    forge = data.get("forge") or {}
    if forge.get("opt_out"):
        forge_txt = "opt-out ON hai, naya forge job shuru nahi hota"
    elif forge.get("active_jobs") is None:
        forge_txt = "state is turn par padhi nahi gayi"
    else:
        forge_txt = f"active jobs {forge['active_jobs']}"
    lines.append(
        f"Forge: {forge_txt}. Missing ability par gates "
        "(scan/lint/schema/probe) ke baad naya skill register karta "
        "hai; gate fail to nahi."
    )
    gate_mode = data.get("gate_mode") or ""
    if gate_mode == "run-everything":
        approvals_txt = (
            "AUTO (gate=run-everything): shell/write bina card khud "
            "chalte hain, approve mat mango; hard gates (delete, "
            "save, credential, public, payment) par card aayega")
    elif gate_mode:
        approvals_txt = (
            f"gate={gate_mode}: mutation/change par approval card "
            "aayega")
    else:
        approvals_txt = "approval card ke baad hi chalte hain"
    lines.append(
        f"Approvals: mutation/change wale tools "
        f"({len(data.get('mutating_tools') or [])}) {approvals_txt}; "
        f"read tools ({len(data.get('read_tools') or [])}) bina card "
        f"chalte hain."
    )
    lines.append(
        "External agents (Muse, Claude) Dot ke bahar hain unless "
        "registry me wired dikhen."
    )
    return "\n".join(lines) + "\n"


def _forge_state(settings) -> dict:
    try:
        path = Path(settings.data_dir) / "forge-state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        jobs = state.get("jobs") or []
        active = sum(
            1 for j in jobs
            if isinstance(j, dict)
            and j.get("status") in ("queued", "running", "paused_yield"))
        return {"opt_out": bool(state.get("opt_out")),
                "active_jobs": active}
    except Exception:  # noqa: BLE001 — state na mile to sach yahi hai
        return {"opt_out": False, "active_jobs": None}


def collect_live(db, settings, registry=None) -> dict:
    """Live sources se data. Har hissa fail-soft: ek registry toote
    to blob us hisse ke bina banta hai, turn kabhi nahi rukta."""
    from . import bots as bots_mod
    from . import gates
    from . import skills as skills_mod
    from . import tools as tools_mod

    try:
        roster = bots_mod.list_bots(db)
    except Exception:  # noqa: BLE001
        roster = list(bots_mod.SEED_BOTS)
    reg = registry if registry is not None else skills_mod.load_skills()
    skill_tools = {name: list(s.tools or []) for name, s in reg.items()}
    connectors = []
    try:
        from . import connectors as conn_mod

        connectors = [
            {"name": c.get("name"), "status": c.get("status")}
            for c in conn_mod.list_connectors(settings, db)
        ]
    except Exception:  # noqa: BLE001
        connectors = []
    try:
        gate_mode = gates.get_autonomy_mode(db)
    except Exception:  # noqa: BLE001
        gate_mode = ""
    return {
        "gate_mode": gate_mode,
        "bots": roster,
        "default_model": getattr(settings, "model", ""),
        "main_bot_id": bots_mod.MAIN_BOT_ID,
        "skills": skill_tools,
        "tools": [s["function"]["name"] for s in tools_mod.TOOL_SCHEMAS],
        "mutating_tools": sorted(gates.MUTATING_TOOLS),
        "read_tools": sorted(gates.READ_TOOLS),
        "connectors": connectors,
        "forge": _forge_state(settings),
    }


def live_arch_facts(db, settings, registry=None) -> str:
    """System-prompt appendix. Fail-soft: kuch bhi toote to khaali
    string, turn aage badhta hai."""
    try:
        return build_arch_facts(collect_live(db, settings, registry))
    except Exception:  # noqa: BLE001
        return ""


def code_snapshot_text() -> str:
    """Committed snapshot: code registries se deterministic generation.

    DB roster ki jagah seed roster, connector status ki jagah sirf
    registry naam (status live blob me aata hai), forge state nahi.
    Drift test isi ko committed file se milata hai.
    """
    from . import bots as bots_mod
    from . import connectors as conn_mod
    from . import gates
    from . import skills as skills_mod
    from . import tools as tools_mod
    from .config import Settings

    reg = skills_mod.load_skills()
    names = list(conn_mod._KNOWN) + ["instagram", "facebook",
                                     "outlook-imap"]
    return build_arch_facts({
        "bots": list(bots_mod.SEED_BOTS),
        "default_model": Settings().model,
        "main_bot_id": bots_mod.MAIN_BOT_ID,
        "skills": {n: list(s.tools or []) for n, s in reg.items()},
        "tools": [s["function"]["name"] for s in tools_mod.TOOL_SCHEMAS],
        "mutating_tools": sorted(gates.MUTATING_TOOLS),
        "read_tools": sorted(gates.READ_TOOLS),
        "connectors": [{"name": n, "status": "registry"} for n in names],
        "forge": {"opt_out": False, "active_jobs": None},
    })
