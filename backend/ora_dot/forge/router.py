"""Two-stage forged-skill router (P8) + trigger collision check (P7).

Stage 1 (cheap filter): score every enabled skill by trigger-keyword
hits only — name + score, no descriptions leave this stage, so a
registry of hundreds of skills costs almost nothing per request.
Stage 2: only the top 5 candidates get their full descriptions
attached; that short list is what a model (later phase) chooses from.

Collision neev (P7): before a new skill joins, find existing skills
whose trigger keywords overlap its own, so two skills never silently
fight over the same phrase.
"""

TOP_N = 5


def _score(entry: dict, text: str) -> int:
    lowered = text.lower()
    score = 0
    for keyword in entry["trigger"].get("keywords", []):
        if keyword and keyword.lower() in lowered:
            # Longer phrases are more specific — weight them more.
            score += 1 + len(keyword.split())
    return score


def cheap_filter(registry, text: str) -> list:
    """Stage 1: [{name, score}] for enabled skills that match at all,
    best first. Deliberately carries no description/schema text."""
    scored = []
    for entry in registry.list(enabled_only=True):
        score = _score(entry, text)
        if score > 0:
            # P7 priority: barabar score par purani proven skill pehle
            # (use zyada, fail kam), nayi skill tabhi jab fit behtar ho.
            proven = entry.get("use_count", 0) - entry.get("fail_count", 0)
            scored.append({"name": entry["name"], "score": score,
                           "_proven": proven})
    scored.sort(key=lambda c: (-c["score"], -c["_proven"], c["name"]))
    return [{"name": c["name"], "score": c["score"]} for c in scored]


def route(registry, text: str, top_n: int = TOP_N) -> list:
    """Stage 1 + stage 2: top-``top_n`` matches with full descriptions
    (and risk class / trigger) attached for the chooser."""
    candidates = cheap_filter(registry, text)[:top_n]
    out = []
    for cand in candidates:
        entry = registry.get(cand["name"])
        if entry is None or not entry["enabled"] or entry.get("archived"):
            continue
        out.append({
            "name": entry["name"],
            "version": entry["version"],
            "score": cand["score"],
            "description": entry["description"],
            "trigger": entry["trigger"],
            "risk_class": entry["risk_class"],
        })
    return out


def find_collisions(registry, manifest_data: dict) -> list:
    """P7 neev: existing skills sharing a trigger keyword with the
    candidate manifest. Returns [{with, shared}] — empty = no clash.
    The candidate itself (same name) is ignored."""
    mine = {k.lower() for k in
            manifest_data.get("trigger", {}).get("keywords", [])}
    collisions = []
    for entry in registry.list():
        if entry["name"] == manifest_data.get("name"):
            continue
        theirs = {k.lower() for k in entry["trigger"].get("keywords", [])}
        shared = sorted(mine & theirs)
        if shared:
            collisions.append({"with": entry["name"], "shared": shared})
    return collisions
