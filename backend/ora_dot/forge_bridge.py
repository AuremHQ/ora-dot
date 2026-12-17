"""Chat -> forge bridge (Teji, 2026-12-16).

Root cause jo ye band karta hai: ForgeLoop sirf POST /api/forge/jobs
se shuru hota tha; chat path gap pehchan kar sentence badal deta tha
par job kabhi submit nahi karta tha. Isliye 'banao' par bhi kuch
develop nahi hua aur model mana karta raha.

Ab agent turn ke end par, ABILITY_MISSING gap milte hi, yahi bridge
wahi ForgeLoop (registry + state file API wala hi) me job submit
karta hai. Ek hi ability ke liye duplicate job nahi banta (active
job wapas milta hai), opt-out par kuch shuru nahi hota, aur koi bhi
fail chat ko nahi rokta — caller ko None milta hai aur reply sach
bolta hai.
"""

from __future__ import annotations

import threading

_loops: dict[str, object] = {}
_lock = threading.Lock()


def _description(result, message: str) -> str:
    # Description ability par keyed hai (reason), user ke shabdon par
    # nahi — taaki 'banao' wala follow-up wahi job pehchane.
    return f"{result.reason} | user task: {str(message)[:300]}"


def get_loop(settings, adapter, generator=None):
    """Ek hi ForgeLoop poore process me, data_dir par keyed.

    Chat bridge aur API (popup poll) dono YAHI loop use karte hain.
    Pehle API apna alag instance banata tha: state sirf __init__ me
    load hota hai, isliye bridge ke submit kiye job API ki memory
    me kabhi aaye hi nahi — GET /api/forge/jobs 200 par jobs=[]
    aur popup kabhi dikha hi nahi (Teji, 2026-12-16 17:16)."""
    key = str(settings.data_dir)
    with _lock:
        loop = _loops.get(key)
        if loop is None:
            from .forge.loop import ForgeLoop
            from .forge.registry import SkillRegistry
            if generator is None:
                from .forge.generator import make_ollama_generator
                generator = make_ollama_generator(adapter)
            loop = ForgeLoop(
                SkillRegistry(settings.data_dir / "forge.sqlite3"),
                settings.data_dir / "forge-state.json",
                generator)
            _loops[key] = loop
        return loop


def start_forge_for_gap(result, message: str, *, settings=None,
                        adapter=None, loop=None):
    """ABILITY_MISSING gap ke liye forge job submit karo.

    Returns job dict, ya None jab opt-out ho / loop na bane.
    Duplicate ka faisla ForgeLoop ka gap-hash UNIQUE claim karta
    hai (INSERT OR IGNORE) — yahan status() padh kar check karna
    check-then-act race tha: 2 simultaneous message dono check
    pass karke 2 job bana dete the (Fix5). Wahi ability ka
    active job ho to submit wahi job wapas karta hai, audit
    entry "forge_duplicate_skipped" ke saath."""
    if loop is None:
        if settings is None or adapter is None:
            return None
        loop = get_loop(settings, adapter)
    if loop.status().get("opt_out"):
        return None
    return loop.submit(result.id, _description(result, message),
                       source="user")
