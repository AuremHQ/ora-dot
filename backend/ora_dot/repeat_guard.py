"""Identical successful tool repeat ka loop guard (2026-12-18 23:17).

Legacy-convert log: recorder.py 3 baar padha gaya,
Get-Content|Select-Object 25 baar chala. Master rule kehta hai
same tool + same args repeat = STOP, par code me sirf FAILED
identical retry gate tha (SIM) — successful repeat bina roke
chalta rehta tha, har baar ek poora model turn kha kar.

Rule: ek turn me identical (tool, args) successful READ teesri
baar nahi chalega. Model ko saaf result milta hai ki ye pehle
ho chuka hai, result upar hai — args badlo ya kaam khatam karo.
Koi bhi successful write/mutate beech me aaye to count reset:
file badli hai, dobara padhna jaiz hai. Failed call count nahi
hota (uska gate SIM hai), mutate tool kabhi block nahi hota.
"""
from __future__ import annotations

import json

# Sirf padhne wale tool repeat-block hote hain. Shell ke liye
# caller classify karke batata hai read hai ya nahi — yahan
# shell ko read mana hai sirf jab caller ne pehle check kiya ho
# (agent loop guard.classify == "read" par hi record karta hai
# shell ko; bina uske shell mutate jaisa bartav karega kyunki
# record() me read=False aayega).
_READ_TOOLS = {
    "read_file", "list_dir", "search_documents", "search_notes",
    "search_chats", "web_search", "browser_open", "browser_read",
    "shell",
}
_MAX_IDENTICAL_SUCCESS = 2


def _sig(name: str, args: dict | None) -> str:
    try:
        return name + ":" + json.dumps(args or {}, sort_keys=True,
                                       default=str)
    except (TypeError, ValueError):
        return name + ":" + repr(args)


class RepeatGuard:
    """Ek turn ka guard. check() run se pehle, record() result ke
    baad. Blocked call run hi nahi hoti."""

    def __init__(self) -> None:
        self._success: dict[str, int] = {}

    def check(self, name: str, args: dict | None,
              read: bool | None = None) -> dict | None:
        if read is None:
            read = name in _READ_TOOLS and name != "shell"
        if not read:
            return None
        if self._success.get(_sig(name, args), 0) \
                >= _MAX_IDENTICAL_SUCCESS:
            return {
                "ok": False,
                "refused_by": "repeat-loop-guard",
                "error": (
                    f"this exact {name} call already ran "
                    f"{_MAX_IDENTICAL_SUCCESS} times this turn and "
                    "succeeded — the result is already above, do "
                    "not repeat it. Change the arguments (a "
                    "different file, range or pattern) or finish "
                    "the task with what you have."),
            }
        return None

    def record(self, name: str, args: dict | None, result,
               read: bool | None = None) -> None:
        ok = isinstance(result, dict) and result.get("ok") is not False \
            and not result.get("approval")
        if not ok:
            return
        if read is None:
            read = name in _READ_TOOLS and name != "shell"
        if not read:
            # Successful write/mutate: duniya badli, purani reads
            # dobara jaiz hain.
            self._success.clear()
            return
        key = _sig(name, args)
        self._success[key] = self._success.get(key, 0) + 1
