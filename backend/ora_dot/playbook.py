"""Team playbooks (Phase 6 — last MausBot borrow-list item).

Export the whole Dot setup — bots (persona + skills + model +
voice), skill definitions, automations/triggers — as ONE Markdown
file, and import such a file back safely. The format is Dot's own
(MausBot's MIT playbooks were the inspiration, not a copy): a
human-readable summary plus one fenced ``json dot-playbook`` block
carrying the exact data. Import parses only that block.

Safety rules, all pinned by tests:

- The file NEVER contains secrets: no webhook secret or hash, no
  tokens, no credentials, no vault anything, no chat history.
  Import refuses any secret-looking key anywhere in the tree.
- Import is two-step: preview computes the exact plan (create /
  skip-identical / conflict per item, plus warnings) and a
  plan_hash; apply needs confirm + that same hash, recomputed —
  what was previewed is what applies.
- Nothing is ever overwritten silently: an existing bot, skill or
  automation that differs is a conflict and is skipped, reported
  by name. The main bot is never overwritten. Skill definitions
  are never written to disk (skills are repo files; a missing or
  different skill is reported, not installed).
- Imported automations land DISABLED — importing a file must not
  start firing jobs. An imported webhook trigger gets a FRESH
  secret, returned once from apply; the old secret never travels.
"""

import hashlib
import json
import re

from . import audit, bots, scheduler, triggers
from . import skills as skills_mod
from .database import Database

FORMAT = "dot-playbook"
VERSION = 1
MAX_PLAYBOOK_CHARS = 512_000
MAX_BOTS = 64
MAX_SKILLS = 128
MAX_AUTOMATIONS = 256

_BLOCK_RE = re.compile(
    r"```json dot-playbook\s*\n(.*?)\n```", re.DOTALL)
# Keys that must never appear in a playbook, at any depth. A file
# carrying one is refused whole — it is either not a playbook or
# someone pasted a secret into it.
_SECRET_KEY_RE = re.compile(
    r"(secret|password|passwd|token|credential|api[_-]?key|"
    r"private[_-]?key|vault|cookie|authorization)", re.IGNORECASE)
_BOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


# --- export ------------------------------------------------------------------

def _skill_dict(skill) -> dict:
    return {
        "name": skill.name,
        "description": skill.description,
        "keywords": list(skill.keywords),
        "tools": list(skill.tools),
        "system_prompt": skill.system_prompt,
        "output_fields": [
            {"name": f.name, "type": f.type,
             "description": f.description}
            for f in skill.output_fields],
    }


def _automation_dict(task: dict) -> dict:
    # Exactly the definition — never ids, run state, or the webhook
    # secret/hash (has_webhook_secret stays behind too).
    return {
        "name": task["name"],
        "instruction": task["instruction"],
        "schedule_kind": task["schedule_kind"],
        "schedule_value": task["schedule_value"],
        "task_type": task["task_type"],
        "enabled": bool(task["enabled"]),
        "trigger_kind": task["trigger_kind"],
        "bot_id": task["bot_id"],
        "event_match": dict(task["event_match"]),
    }


def export_data(db: Database, skill_registry: dict) -> dict:
    return {
        "format": FORMAT,
        "version": VERSION,
        "bots": [
            {k: bot[k] for k in
             ("id", "name", "job", "instructions", "model", "voice",
              "skills")}
            for bot in bots.list_bots(db)],
        "skills": [_skill_dict(skill_registry[name])
                   for name in sorted(skill_registry)],
        "automations": [_automation_dict(t)
                        for t in scheduler.list_tasks(db)],
    }


def export_playbook(db: Database, skill_registry: dict) -> str:
    """The whole setup as one Markdown file. Human summary first,
    exact data in the fenced block import reads."""
    data = export_data(db, skill_registry)
    lines = [
        "# Dot playbook",
        "",
        ("One file with this Dot's whole setup: bots, skills and "
         "automations. Import it from the Bots sidebar in Dot — "
         "you will see a preview of exactly what will be created "
         "before anything applies. Nothing in this file is a "
         "secret: no passwords, tokens or webhook secrets travel "
         "in a playbook."),
        "",
        f"## Bots ({len(data['bots'])})",
        "",
    ]
    for bot in data["bots"]:
        voice = bot["voice"] or "default voice"
        model = bot["model"] or "default model"
        skill_text = (", ".join(bot["skills"])
                      if bot["skills"] else "all skills")
        lines.append(
            f"- **{bot['name']}** (`{bot['id']}`) — {bot['job']} "
            f"Model: {model}. Voice: {voice}. Skills: {skill_text}.")
    lines += ["", f"## Skills ({len(data['skills'])})", ""]
    for skill in data["skills"]:
        lines.append(f"- **{skill['name']}** — {skill['description']}")
    lines += ["", f"## Automations ({len(data['automations'])})", ""]
    if not data["automations"]:
        lines.append("- None yet.")
    for task in data["automations"]:
        when = (f"{task['schedule_kind']} {task['schedule_value']}"
                if task["trigger_kind"] == "schedule"
                else f"{task['trigger_kind']} trigger")
        state = "enabled" if task["enabled"] else "disabled"
        lines.append(
            f"- **{task['name']}** — {when}, bot `{task['bot_id']}`, "
            f"{state}. {task['instruction']}")
    lines += [
        "",
        ("Imported automations land disabled, and an imported "
         "webhook trigger gets a fresh secret shown once — the old "
         "secret is never in this file."),
        "",
        "```json dot-playbook",
        json.dumps(data, indent=2, ensure_ascii=False),
        "```",
        "",
    ]
    return "\n".join(lines)


# --- import: parse + validate ------------------------------------------------

def _find_secret_key(node, path: str = "") -> str | None:
    if isinstance(node, dict):
        for key, value in node.items():
            if _SECRET_KEY_RE.search(str(key)):
                return f"{path}.{key}" if path else str(key)
            found = _find_secret_key(value, f"{path}.{key}" if path
                                     else str(key))
            if found:
                return found
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found = _find_secret_key(value, f"{path}[{i}]")
            if found:
                return found
    return None


def parse_playbook(markdown: str) -> dict:
    """Parse + validate a playbook file. Returns {"ok", "data"} or
    {"ok": False, "error"} — never a partial import."""
    if not isinstance(markdown, str) or not markdown.strip():
        return _err("the playbook file is empty")
    if len(markdown) > MAX_PLAYBOOK_CHARS:
        return _err(
            f"the playbook file is over {MAX_PLAYBOOK_CHARS} "
            "characters — refusing it whole")
    match = _BLOCK_RE.search(markdown)
    if match is None:
        return _err("no ```json dot-playbook block found — this is "
                    "not a Dot playbook file")
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        return _err(f"the playbook data block is not valid JSON: {exc}")
    if not isinstance(data, dict):
        return _err("the playbook data must be a JSON object")
    secret_key = _find_secret_key(data)
    if secret_key:
        return _err(
            f"the playbook contains a secret-looking key "
            f"({secret_key}) — playbooks never carry secrets; "
            "refusing the file whole")
    if data.get("format") != FORMAT:
        return _err("the playbook format is not 'dot-playbook'")
    if data.get("version") != VERSION:
        return _err(
            f"playbook version {data.get('version')!r} is not "
            f"supported (this Dot reads version {VERSION})")
    for key, cap in (("bots", MAX_BOTS), ("skills", MAX_SKILLS),
                     ("automations", MAX_AUTOMATIONS)):
        value = data.get(key)
        if not isinstance(value, list):
            return _err(f"playbook '{key}' must be a list")
        if len(value) > cap:
            return _err(f"playbook has over {cap} {key} — refusing")
        if not all(isinstance(v, dict) for v in value):
            return _err(f"every playbook {key} entry must be an object")
    return {"ok": True, "data": data}


def _bot_fields(raw: dict) -> dict:
    return {
        "id": str(raw.get("id") or ""),
        "name": str(raw.get("name") or "").strip(),
        "job": str(raw.get("job") or "").strip(),
        "instructions": str(raw.get("instructions") or "").strip(),
        "model": str(raw.get("model") or "").strip(),
        "voice": str(raw.get("voice") or "").strip(),
        "skills": list(raw.get("skills") or []),
    }


def _same_bot(existing: dict, wanted: dict) -> bool:
    return all(existing[k] == wanted[k] for k in
               ("name", "job", "instructions", "model", "voice",
                "skills"))


def _same_automation(existing: dict, wanted: dict,
                     bot_map: dict) -> bool:
    return (
        existing["name"] == wanted["name"]
        and existing["instruction"] == wanted["instruction"]
        and existing["schedule_kind"] == wanted["schedule_kind"]
        and str(existing["schedule_value"])
        == str(wanted["schedule_value"])
        and existing["task_type"] == wanted["task_type"]
        and existing["trigger_kind"] == wanted["trigger_kind"]
        and existing["bot_id"] == bot_map.get(wanted["bot_id"],
                                              wanted["bot_id"])
        and existing["event_match"] == wanted["event_match"])


def _plan(db: Database, data: dict, skill_registry: dict,
          installed_models: set[str] | None,
          downloaded_voices: set[str] | None) -> dict:
    """The exact import plan against the CURRENT database. Pure
    read — preview and apply both compute it, and the hash binds
    them together."""
    warnings: list[str] = []
    existing_bots = {b["id"]: b for b in bots.list_bots(db)}
    skill_names = set(skill_registry)

    bot_plan = []
    bot_map: dict[str, str] = {}
    for raw in data["bots"]:
        wanted = _bot_fields(raw)
        entry = {"id": wanted["id"], "name": wanted["name"]}
        error = bots._validate(
            wanted["name"], wanted["job"], wanted["instructions"],
            wanted["skills"], skill_names, voice=wanted["voice"])
        if error:
            entry.update(action="invalid", detail=error)
            bot_plan.append(entry)
            continue
        if (installed_models is not None and wanted["model"]
                and wanted["model"] not in installed_models):
            warnings.append(
                f"Bot '{wanted['name']}': model '{wanted['model']}' "
                "is not installed here — it will import on the "
                "default model.")
            wanted = {**wanted, "model": ""}
        if (downloaded_voices is not None and wanted["voice"]
                and wanted["voice"] not in downloaded_voices):
            warnings.append(
                f"Bot '{wanted['name']}': voice '{wanted['voice']}' "
                "is not downloaded on this PC yet — read-aloud "
                "will say so until it is.")
        existing = existing_bots.get(wanted["id"])
        if existing is not None and _same_bot(existing, wanted):
            entry.update(action="skip_identical",
                         detail="already here, unchanged")
            bot_map[wanted["id"]] = wanted["id"]
        elif existing is not None:
            entry.update(
                action="conflict",
                detail="a different bot with this id already "
                       "exists — never overwritten")
            bot_map[wanted["id"]] = wanted["id"]
        else:
            keep_id = bool(_BOT_ID_RE.match(wanted["id"]))
            entry.update(
                action="create",
                detail=("keeps its id" if keep_id
                        else "gets a fresh id (unsafe id in file)"),
                keep_id=keep_id, fields=wanted)
            bot_map[wanted["id"]] = wanted["id"] if keep_id else ""
        bot_plan.append(entry)

    skill_plan = []
    for raw in data["skills"]:
        name = str(raw.get("name") or "")
        entry = {"name": name}
        try:
            parsed = skills_mod.parse_skill(raw, f"playbook:{name}")
        except skills_mod.SkillError as exc:
            entry.update(action="invalid", detail=str(exc))
            skill_plan.append(entry)
            continue
        existing = skill_registry.get(name)
        if existing is None:
            entry.update(
                action="missing",
                detail="not in this Dot — skills are never "
                       "installed from a playbook")
        elif _skill_dict(existing) == _skill_dict(parsed):
            entry.update(action="skip_identical",
                         detail="already here, unchanged")
        else:
            entry.update(
                action="conflict",
                detail="this Dot's skill differs — never overwritten")
        skill_plan.append(entry)

    existing_tasks = scheduler.list_tasks(db)
    automation_plan = []
    for raw in data["automations"]:
        wanted = {
            "name": str(raw.get("name") or "").strip(),
            "instruction": str(raw.get("instruction") or "").strip(),
            "schedule_kind": str(raw.get("schedule_kind") or ""),
            "schedule_value": str(raw.get("schedule_value") or ""),
            "task_type": str(raw.get("task_type") or "task"),
            "trigger_kind": str(raw.get("trigger_kind")
                                or "schedule"),
            "bot_id": str(raw.get("bot_id") or "main"),
            "event_match": dict(raw.get("event_match") or {}),
        }
        entry = {"name": wanted["name"]}
        error = (
            scheduler._validate_schedule(wanted["schedule_kind"],
                                         wanted["schedule_value"])
            or scheduler._validate_trigger(wanted["trigger_kind"],
                                           wanted["event_match"])
            or (None if wanted["name"] and wanted["instruction"]
                else "an automation needs a name and an instruction")
            or (None if wanted["task_type"] in scheduler.TASK_TYPES
                else "task_type must be 'task' or 'digest'"))
        if error:
            entry.update(action="invalid", detail=error)
            automation_plan.append(entry)
            continue
        if any(_same_automation(t, wanted, bot_map)
               for t in existing_tasks):
            entry.update(action="skip_identical",
                         detail="already here, unchanged")
        elif any(t["name"] == wanted["name"] for t in existing_tasks):
            entry.update(
                action="conflict",
                detail="a different automation with this name "
                       "already exists — never overwritten")
        else:
            entry.update(action="create", fields=wanted)
            if wanted["trigger_kind"] == "webhook":
                warnings.append(
                    f"Automation '{wanted['name']}': webhook trigger "
                    "gets a FRESH secret at import (shown once) — "
                    "the old secret never travels in a playbook.")
        automation_plan.append(entry)

    if any(a["action"] == "create" for a in automation_plan):
        warnings.append(
            "Imported automations land DISABLED — enable them in "
            "Triggers when you are ready. Importing never starts "
            "firing jobs on its own.")
    return {"bots": bot_plan, "skills": skill_plan,
            "automations": automation_plan, "warnings": warnings,
            "bot_map": bot_map}


def _plan_hash(data: dict, plan: dict) -> str:
    canonical = json.dumps(
        {"data": data,
         "actions": [[e.get("name"), e["action"]]
                     for group in ("bots", "skills", "automations")
                     for e in plan[group]]},
        sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def preview_import(db: Database, markdown: str, skill_registry: dict,
                   installed_models: set[str] | None = None,
                   downloaded_voices: set[str] | None = None) -> dict:
    parsed = parse_playbook(markdown)
    if not parsed["ok"]:
        return parsed
    plan = _plan(db, parsed["data"], skill_registry,
                 installed_models, downloaded_voices)
    public = {k: [{kk: vv for kk, vv in e.items() if kk != "fields"}
                  for e in plan[k]]
              for k in ("bots", "skills", "automations")}
    public["warnings"] = plan["warnings"]
    return {"ok": True, "plan": public,
            "plan_hash": _plan_hash(parsed["data"], plan)}


def apply_import(db: Database, markdown: str, plan_hash: str,
                 skill_registry: dict,
                 installed_models: set[str] | None = None,
                 downloaded_voices: set[str] | None = None) -> dict:
    """Apply a previewed playbook. The plan is recomputed against
    the current database and must hash to the previewed value —
    a changed file or changed state refuses, nothing half-applies
    from a stale preview."""
    parsed = parse_playbook(markdown)
    if not parsed["ok"]:
        return parsed
    plan = _plan(db, parsed["data"], skill_registry,
                 installed_models, downloaded_voices)
    if _plan_hash(parsed["data"], plan) != (plan_hash or ""):
        return _err(
            "the playbook or this Dot changed since the preview — "
            "preview again and apply the new plan")
    created = {"bots": [], "automations": []}
    skipped, conflicts, invalid = [], [], []
    webhook_secrets = []
    bot_map = dict(plan["bot_map"])
    skill_names = set(skill_registry)

    for entry in plan["bots"]:
        if entry["action"] == "create":
            fields = entry["fields"]
            result = bots.create_bot(
                db, fields["name"], job=fields["job"],
                instructions=fields["instructions"],
                model=fields["model"], skills=fields["skills"],
                skill_names=skill_names, voice=fields["voice"],
                bot_id=fields["id"] if entry["keep_id"] else None)
            if not result.get("ok"):
                return _err(f"bot '{fields['name']}': "
                            f"{result['error']}")
            bot_map[fields["id"]] = result["bot"]["id"]
            created["bots"].append(result["bot"]["name"])
        elif entry["action"] == "skip_identical":
            skipped.append(f"bot {entry['name']}")
        elif entry["action"] == "conflict":
            conflicts.append(f"bot {entry['name']}")
        else:
            invalid.append(f"bot {entry['name']}: {entry['detail']}")

    for entry in plan["skills"]:
        if entry["action"] == "skip_identical":
            skipped.append(f"skill {entry['name']}")
        elif entry["action"] in ("conflict", "missing"):
            conflicts.append(f"skill {entry['name']}")
        else:
            invalid.append(f"skill {entry['name']}: {entry['detail']}")

    for entry in plan["automations"]:
        if entry["action"] == "create":
            fields = entry["fields"]
            result = triggers.create_trigger(
                db, name=fields["name"],
                instruction=fields["instruction"],
                trigger_kind=fields["trigger_kind"],
                schedule_kind=fields["schedule_kind"],
                schedule_value=fields["schedule_value"],
                bot_id=bot_map.get(fields["bot_id"]) or "main",
                event_match=fields["event_match"])
            if not result.get("ok"):
                return _err(f"automation '{fields['name']}': "
                            f"{result['error']}")
            # Lands disabled — importing never starts firing jobs.
            scheduler.update_task(db, result["task"]["id"],
                                  enabled=False)
            if result.get("webhook_secret"):
                webhook_secrets.append({
                    "name": fields["name"],
                    "path": fields["event_match"].get("path", ""),
                    "secret": result["webhook_secret"],
                })
            created["automations"].append(fields["name"])
        elif entry["action"] == "skip_identical":
            skipped.append(f"automation {entry['name']}")
        elif entry["action"] == "conflict":
            conflicts.append(f"automation {entry['name']}")
        else:
            invalid.append(
                f"automation {entry['name']}: {entry['detail']}")

    audit.log_event(
        db, actor="user", kind="playbook", action="import",
        target="dot-playbook",
        detail=(f"bots+{len(created['bots'])} "
                f"automations+{len(created['automations'])} "
                f"skipped={len(skipped)} conflicts={len(conflicts)}"),
        status="ok")
    return {"ok": True, "created": created, "skipped": skipped,
            "conflicts": conflicts, "invalid": invalid,
            "warnings": plan["warnings"],
            "webhook_secrets": webhook_secrets}
