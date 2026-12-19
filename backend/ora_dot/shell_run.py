"""Shell v2 — how Dot runs one command on the PC (Phase 8).

What the old one-liner (`subprocess.run(..., shell=True)`) could not do:

* a working folder (``cwd``) with a safe default (the user's work folder)
  that is held to the same wall as the file tools;
* a per-call timeout with a hard cap, so a 90 s build is not killed at
  the 60 s default and nothing can ask for "a week";
* live output while it runs, and a way to cancel it;
* output that keeps the START and the END (the error is almost always at
  the end), with stdout and stderr kept apart;
* a kill that takes the WHOLE process group, so a build's grandchildren
  never survive a timeout or a cancel;
* PowerShell (or cmd / bash) chosen by a parameter, never by the model
  splicing text into another shell string.

Nothing here decides whether a command is *allowed* — that is the guard
(scope) and the gate (card). This module only runs what they let through
and reports truthfully what happened.
"""

from __future__ import annotations

import base64
import codecs
import contextlib
import math
import os
import re
import shutil
import signal
import subprocess  # nosec B404 — this IS the shell tool
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from . import guard

MAX_TIMEOUT_S = 600          # hard cap on any one command
OUTPUT_LIMIT = 8000          # chars per stream handed back to the model
LIVE_TAIL_CHARS = 4000       # what the live view keeps
_KEEP_FINISHED = 20          # finished runs kept for a late `live()`
SHELLS = ("auto", "powershell", "cmd", "bash")
LONG_SCRIPT_BYTES = 6144     # isse lambi script temp .ps1 se chalti hai
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


# --- small pure helpers --------------------------------------------------

def clamp_timeout(settings, value) -> int:
    """Seconds to allow: the setting by default, else the asked value
    clamped to 1..MAX_TIMEOUT_S. Junk (text, NaN, bool) = the default."""
    default = int(getattr(settings, "tool_timeout_seconds", 60) or 60)
    default = max(1, min(default, MAX_TIMEOUT_S))
    if value is None or isinstance(value, bool):
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(n):
        return default
    if n == float("inf"):
        return MAX_TIMEOUT_S
    return int(max(1, min(n, MAX_TIMEOUT_S)))


def _split(limit: int) -> tuple[int, int]:
    head = max(1, limit // 4)
    return head, max(1, limit - head)


def head_tail(text, limit: int = OUTPUT_LIMIT) -> tuple[str, bool]:
    """``text`` cut to ~``limit`` chars keeping its first quarter and
    last three quarters. Returns (text, was_cut)."""
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text, False
    head_n, tail_n = _split(limit)
    omitted = len(text) - head_n - tail_n
    return (f"{text[:head_n]}\n...[{omitted} chars omitted]...\n"
            f"{text[-tail_n:]}"), True


class _Capture:
    """Bounded stream buffer: first quarter + last three quarters of
    what the process wrote, however much that is."""

    def __init__(self, limit: int = OUTPUT_LIMIT):
        self.head_n, self.tail_n = _split(limit)
        self.head = ""
        self.tail = ""
        self.total = 0

    def feed(self, text: str) -> None:
        text = _ANSI.sub("", text)
        self.total += len(text)
        if len(self.head) < self.head_n:
            take = self.head_n - len(self.head)
            self.head += text[:take]
            text = text[take:]
        if text:
            self.tail = (self.tail + text)[-self.tail_n:]

    def render(self) -> tuple[str, bool]:
        kept = len(self.head) + len(self.tail)
        if self.total <= kept:
            return self.head + self.tail, False
        omitted = self.total - kept
        return (f"{self.head}\n...[{omitted} chars omitted]...\n"
                f"{self.tail}"), True


# PowerShell-only syntax the model writes without choosing
# shell=powershell (approval #110: an if/Test-Path command landed in
# cmd.exe and died with 'was unexpected at this time'). Strong markers
# only, so plain cmd/bash text (echo %PATH%, if exist, Hello-World)
# is never rerouted.
_PS_CMDLET = re.compile(
    r"\b(?:Get|Set|New|Remove|Copy|Move|Rename|Test|Select|Where|"
    r"ForEach|Sort|Group|Measure|Write|Read|Out|ConvertTo|ConvertFrom|"
    r"Invoke|Start|Stop|Restart|Push|Pop|Expand|Compress|Resolve|"
    r"Split|Join|Clear|Add|Import|Export|Install|Uninstall|Update|"
    r"Enable|Disable|Register|Unregister)-[A-Z][A-Za-z]+\b")
_PS_SYNTAX = re.compile(
    r"\$env:|\$_\b|\$PS[A-Za-z]*\b|@\{|\[System\.|"
    r"\s-(?:eq|ne|gt|ge|lt|le|like|notlike|match|notmatch|contains|"
    r"and|or|not)\s")


def looks_like_powershell(command: str) -> bool:
    text = str(command or "")
    return bool(_PS_CMDLET.search(text) or _PS_SYNTAX.search(text))


def resolve_shell(command: str, shell: str = "auto") -> str:
    """The shell that will REALLY run this command. ``auto`` (and an
    explicit ``cmd``) carrying PowerShell syntax goes to PowerShell —
    cmd.exe cannot parse it. An explicit bash/powershell choice and
    plain cmd/bash text are left exactly as asked."""
    shell = (shell or "auto").lower()
    if shell in ("auto", "cmd") and looks_like_powershell(command):
        return "powershell"
    return shell


def is_windows() -> bool:
    return os.name == "nt"


# --- Windows Unix-ism wall (approval #133, 2026-12-17) -------------------
# Model ne `git clone ... 2>&1 | head -5` likha, shell=auto cmd.exe me
# gaya aur raw "'head' is not recognized" user ko dikha. PowerShell
# syntax ka reroute pehle se tha, Unix commands ka nahi. Ab card banne
# se PEHLE: jo Unix command pakka translate hoti hai wo PowerShell ban
# jati hai (card par wahi dikhta hai jo chalega), jo nahi hoti wo saaf
# Hinglish refusal ke saath rukti hai taaki model dobara likhe — raw
# cmd error user tak kabhi nahi pahunchta.

_UNIX_REFUSE = {
    "sed", "awk", "gawk", "mawk", "xargs", "chmod", "chown", "chgrp",
    "ln", "less", "export", "source", "alias", "unalias", "history",
    "jobs", "fg", "bg", "top", "htop", "nano", "vim", "vi", "emacs",
    "printf", "basename", "dirname", "realpath", "readlink", "stat",
    "du", "df", "free", "uname", "env", "printenv", "open", "xdg-open",
    "test", "[", "[[", "eval", "exec", "trap", "shift", "let",
}
_TOKEN = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')


def _unix_refusal(word: str) -> dict:
    return {"ok": False, "refused_by": "windows-unixism",
            "error": (f"ye Unix command hai ('{word}') — Windows "
                      "PowerShell me ye nahi chalegi, isliye card "
                      "nahi khula aur kuch run nahi hua. Wahi kaam "
                      "PowerShell command me likh kar dobara bhejo "
                      "(jaise head ki jagah Select-Object -First, "
                      "grep ki jagah Select-String, ls ki jagah "
                      "Get-ChildItem).")}


def _split_separators(command: str) -> list[tuple[str, str]]:
    """[(separator_before, segment)] — separators outside quotes and
    ()/{} /[] nesting; ``2>&1`` is a redirection, not a separator."""
    parts: list[tuple[str, str]] = []
    buf: list[str] = []
    sep = ""
    quote = ""
    depth = 0
    text = str(command or "")
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        two = text[i:i + 2]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in "({[":
            depth += 1
            buf.append(ch)
        elif ch in ")}]":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and two in ("&&", "||"):
            parts.append((sep, "".join(buf).strip()))
            sep, buf = two, []
            i += 1
        elif depth == 0 and ch in "|;\n":
            parts.append((sep, "".join(buf).strip()))
            sep, buf = (";" if ch == "\n" else ch), []
        elif depth == 0 and ch == "&" and not (
                buf and buf[-1] == ">"):
            parts.append((sep, "".join(buf).strip()))
            sep, buf = "&", []
        else:
            buf.append(ch)
        i += 1
    parts.append((sep, "".join(buf).strip()))
    return [(s, p) for s, p in parts if p]


def _first_word(segment: str) -> tuple[str, list[str]]:
    toks = _TOKEN.findall(segment.strip())
    if not toks:
        return "", []
    word = re.split(r"[\\/]", toks[0].strip("\"'"))[-1].lower()
    return word.removesuffix(".exe"), toks[1:]


def _flags(args: list[str], allowed: str):
    """(flag_letters, rest) or None on an unknown flag."""
    letters = ""
    rest: list[str] = []
    for a in args:
        if a.startswith("-") and len(a) > 1 and not rest \
                and not a[1].isdigit():
            bad = [c for c in a[1:] if c not in allowed]
            if bad:
                return None
            letters += a[1:]
        else:
            rest.append(a)
    return letters, rest


def _findstr_refusal() -> dict:
    return {"ok": False, "refused_by": "findstr-no-pattern",
            "error": ("findstr ko search string chahiye — bina "
                      "pattern ke wo raw 'FINDSTR: No search "
                      "strings' error deta hai, isliye kuch run "
                      "nahi hua. PowerShell me ye likho: "
                      "Select-String -Pattern '<search text>' "
                      "-Path '<full file path>'")}


def _findstr_has_pattern(args: list[str]) -> bool:
    for a in args:
        low = a.lower()
        if low in ("/?", "-?", "--help"):
            return True
        if low.startswith(("/c:", "/g:", "/f:")):
            return True
        if not a.startswith(("/", "-")):
            return True             # pehla non-flag = search text
    return False


def _translate_segment(segment: str):
    """(new_segment, changed) or a refusal dict. Only shapes whose
    PowerShell meaning is certain are translated."""
    word, args = _first_word(segment)
    if not word:
        return segment, False
    # findstr bina search string (2026-12-18 23:17 red): raw
    # FINDSTR error user tak gaya. Card/run se pehle roko, sahi
    # Select-String shakal batao. cmd /c ke andar wala bhi.
    if word == "findstr" and not _findstr_has_pattern(args):
        return _findstr_refusal()
    if word == "cmd":
        inner = [a for a in args if a.lower() not in ("/c", "/k")]
        if inner and inner[0].strip("\"'").lower() \
                .removesuffix(".exe") == "findstr" \
                and not _findstr_has_pattern(inner[1:]):
            return _findstr_refusal()
    if word in _UNIX_REFUSE:
        return _unix_refusal(word)
    if word == "find" and any(
            a in ("-name", "-type", "-delete", "-exec", "-mtime",
                  "-size", "-path") for a in args):
        return _unix_refusal("find")
    if word in ("head", "tail"):
        count, files, i = 10, [], 0
        while i < len(args):
            a = args[i]
            if a == "-n" and i + 1 < len(args) \
                    and args[i + 1].isdigit():
                count, i = int(args[i + 1]), i + 2
            elif re.fullmatch(r"-\d+", a):
                count, i = int(a[1:]), i + 1
            elif re.fullmatch(r"-n\d+", a):
                count, i = int(a[2:]), i + 1
            elif a.startswith("--lines=") and a[8:].isdigit():
                count, i = int(a[8:]), i + 1
            elif a.startswith("-"):
                return _unix_refusal(word)
            else:
                files.append(a)
                i += 1
        if len(files) > 1:
            return _unix_refusal(word)
        if files:
            verb = "-TotalCount" if word == "head" else "-Tail"
            return f"Get-Content {files[0]} {verb} {count}", True
        verb = "-First" if word == "head" else "-Last"
        return f"Select-Object {verb} {count}", True
    if word == "grep":
        parsed = _flags(args, "inrRFv")
        if parsed is None:
            return _unix_refusal(word)
        letters, rest = parsed
        if not rest:
            return _unix_refusal(word)
        pattern, files = rest[0], rest[1:]
        opts = f"-Pattern {pattern}"
        if "i" not in letters:
            opts += " -CaseSensitive"
        if "F" in letters:
            opts += " -SimpleMatch"
        if "v" in letters:
            opts += " -NotMatch"
        if ("r" in letters or "R" in letters) and files:
            return (f"Get-ChildItem -Recurse -File {files[0]} | "
                    f"Select-String {opts}"), True
        if files:
            return (f"Select-String {opts} "
                    f"-Path {','.join(files)}"), True
        return f"Select-String {opts}", True
    if word == "ls":
        parsed = _flags(args, "laR1hF")
        if parsed is None:
            return _unix_refusal(word)
        letters, rest = parsed
        out = "Get-ChildItem"
        if "a" in letters:
            out += " -Force"
        if "R" in letters:
            out += " -Recurse"
        return " ".join([out, *rest]), True
    if word in ("cat", "type"):
        if not args or any(a.startswith("-") for a in args):
            return _unix_refusal(word)
        return " ".join(["Get-Content", *args]), True
    if word == "pwd" and not args:
        return "Get-Location", True
    if word == "which" and args:
        return " ".join(["Get-Command", *args]), True
    if word == "date" and not args:
        return "Get-Date", True
    if word == "touch":
        if len(args) != 1 or args[0].startswith("-"):
            return _unix_refusal(word)
        path = args[0].strip("\"'")
        quoted = "'" + path.replace("'", "''") + "'"
        return (f"if (-not (Test-Path {quoted})) "
                f"{{ New-Item -ItemType File -Path {quoted} "
                f"| Out-Null }}"), True
    if word == "wc":
        parsed = _flags(args, "lwc")
        if parsed is None:
            return _unix_refusal(word)
        letters, rest = parsed
        measure_opts: list[str] = []
        if not letters or "l" in letters:
            measure_opts.append("-Line")
        if not letters or "w" in letters:
            measure_opts.append("-Word")
        if not letters or "c" in letters:
            measure_opts.append("-Character")
        measure = "Measure-Object " + " ".join(measure_opts)
        if rest:
            return f"Get-Content {rest[0]} | {measure}", True
        return measure, True
    if word in ("rm", "del"):
        if word == "del":
            flags = [a.lower() for a in args if a.startswith("/")]
            rest = [a for a in args if not a.startswith("/")]
            if any(f not in ("/q", "/s", "/f") for f in flags) \
                    or not rest:
                return _unix_refusal(word)
            out = "Remove-Item"
            if "/s" in flags:
                out += " -Recurse"
            if "/q" in flags or "/f" in flags:
                out += " -Force"
            return " ".join([out, *rest]), True
        parsed = _flags(args, "rRf")
        if parsed is None or not parsed[1]:
            return _unix_refusal(word)
        letters, rest = parsed
        out = "Remove-Item"
        if "r" in letters or "R" in letters:
            out += " -Recurse"
        if "f" in letters:
            out += " -Force"
        return " ".join([out, *rest]), True
    if word in ("cp", "copy"):
        parsed = _flags(args, "rRf")
        if parsed is None or len(parsed[1]) < 2:
            return _unix_refusal(word)
        letters, rest = parsed
        out = "Copy-Item"
        if "r" in letters or "R" in letters:
            out += " -Recurse"
        if "f" in letters:
            out += " -Force"
        return " ".join([out, *rest]), True
    if word in ("mv", "move"):
        parsed = _flags(args, "f")
        if parsed is None or len(parsed[1]) < 2:
            return _unix_refusal(word)
        letters, rest = parsed
        out = "Move-Item" + (" -Force" if "f" in letters else "")
        return " ".join([out, *rest]), True
    if word == "mkdir":
        parsed = _flags(args, "p")
        if parsed is None or not parsed[1]:
            return _unix_refusal(word)
        letters, rest = parsed
        out = "New-Item -ItemType Directory"
        if "p" in letters:
            out += " -Force"
        return f"{out} -Path {','.join(rest)}", True
    if word == "rmdir" and args:
        return " ".join(["Remove-Item", *args]), True
    if word == "curl":
        # PowerShell me curl ek alias hai (Invoke-WebRequest) — asal
        # curl.exe hi chalega, warna flags toot-te hain.
        return " ".join(["curl.exe", *args]), True
    if word == "cd" and args[:1] in (["/d"], ["/D"]):
        return " ".join(["Set-Location", *args[1:]]), True
    if word == "dir" and any(a.startswith("/") for a in args):
        flags = [a.lower() for a in args if a.startswith("/")]
        rest = [a for a in args if not a.startswith("/")]
        if any(f not in ("/b", "/s", "/a") for f in flags):
            return _unix_refusal(word)
        out = "Get-ChildItem"
        if "/s" in flags:
            out += " -Recurse"
        if "/a" in flags:
            out += " -Force"
        if "/b" in flags:
            out += " -Name"
        return " ".join([out, *rest]), True
    if word == "kill" and args and all(
            a.isdigit() for a in args):
        return "Stop-Process -Id " + ",".join(args), True
    return segment, False


# Nested `powershell -Command "..."` (approval #137, 2026-12-17):
# model command ko ek aur PowerShell layer me lapet deta hai. Shell
# auto->PowerShell reroute hone par OUTER PowerShell double-quote ke
# andar ke $_ / $variables pehle hi expand kar deta hai (khali), inner
# ko `.LineNumber` jaisa aadha text milta hai -> ParserError. Ilaaj:
# card banne se pehle wrapper utaaro, inner command seedha PowerShell
# shell (argv) me chalegi, $_ bilkul waisa rahega. Card par inner hi
# dikhega — wahi jo asal me chalega.
_PS_WRAPPER = re.compile(
    r"^(?:powershell|pwsh)(?:\.exe)?"
    r"(?:\s+-(?:NoProfile|NonInteractive|NoLogo|Sta|Mta))*"
    r"(?:\s+-ExecutionPolicy\s+\w+)?"
    r"(?:\s+-(?:NoProfile|NonInteractive|NoLogo|Sta|Mta))*"
    r"\s+-(?:Command|c)\s+(.+)$",
    re.IGNORECASE | re.DOTALL)


def _unwrap_powershell(command: str) -> str | None:
    """Inner command of a nested powershell -Command wrapper, or
    None when the command is not (only) that wrapper. Quoted payload
    must consume the rest — trailing junk stays untouched rather
    than guessed at."""
    m = _PS_WRAPPER.match(str(command or "").strip())
    if not m:
        return None
    payload = m.group(1).strip()
    if len(payload) >= 2 and payload[0] in "\"'":
        quote = payload[0]
        # Closing quote = aakhri quote; uske baad sirf khali jagah.
        end = payload.rfind(quote)
        if end <= 0 or payload[end + 1:].strip():
            return None
        inner = payload[1:end]
        if quote == '"':
            inner = inner.replace('\\"', '"')
        return inner.strip() or None
    return payload or None


def normalize_windows_command(command: str, shell: str = "auto",
                              windows: bool | None = None) -> dict:
    """Windows par Unix command ka faisla card se pehle.

    Returns {ok, command, shell, changed} ya refusal
    {ok: False, refused_by, error}. Explicit bash aur non-Windows
    bilkul untouched; plain cmd text bhi untouched."""
    command = str(command or "").strip()
    shell = str(shell or "auto").lower()
    if windows is None:
        windows = is_windows()
    if not windows or shell == "bash" or not command:
        return {"ok": True, "command": command, "shell": shell,
                "changed": False}
    original = command
    # Nested powershell -Command wrapper utaaro (approval #137);
    # do layer tak, usse zyada model ki galti card par dikhegi.
    for _ in range(2):
        inner = _unwrap_powershell(command)
        if inner is None:
            break
        command, shell = inner, "powershell"
    parts = _split_separators(command)
    translated: list[tuple[str, str]] = []
    changed = False
    for sep, segment in parts:
        out = _translate_segment(segment)
        if isinstance(out, dict):
            return out
        new_segment, seg_changed = out
        # /dev/null PowerShell me file ban jata hai — $null sahi hai.
        if "/dev/null" in new_segment:
            new_segment = new_segment.replace("/dev/null", "$null")
            seg_changed = True
        changed = changed or seg_changed
        translated.append((sep, new_segment))
    ps_syntax = looks_like_powershell(command)
    # Semicolon chain (approval #151/#152, 2026-12-18): quotes ke
    # bahar ka `;` PowerShell/bash ka separator hai, cmd.exe ka nahi
    # — cmd me wo argument ban jata hai ("Unknown option:
    # --version;"). Plain exe chain me na Unix translation hota hai
    # na PowerShell syntax, isliye pehle wo auto (cmd) me reh jati
    # thi. _split_separators quotes ke andar ka `;` pehle hi alag
    # rakhta hai (python -c "a;b" chain nahi hai); aakhir me chipka
    # `;` bhi separator hi hai, argument nahi.
    semicolon_chain = any(sep == ";" for sep, _ in translated) \
        or command.rstrip().endswith(";")
    # '&' chain (2026-12-18 23:17 red): cmd/Unix me '&' separator
    # hai (dono chalao), PowerShell 5.1 me nahi. Pehle poora
    # command refuse hota tha. Matlab pakka hai — PowerShell me
    # wahi kaam ';' karta hai — isliye translate karo, refuse
    # nahi. Sirf shuru wala '&' call operator hai (& 'x.exe'),
    # wo waisa hi rahega. Guard normalized text ko hi check
    # karta hai, isliye koi step wall se nahi bachta.
    amp_chain = any(sep == "&" for sep, _ in translated[1:])
    if not changed and not ps_syntax and not semicolon_chain \
            and not (amp_chain and shell == "powershell"):
        return {"ok": True, "command": command, "shell": shell,
                "changed": command != original}
    # PowerShell 5.1 me && / || nahi hote — $? wali shakal banti hai,
    # matlab wahi: pehla fail to dusra nahi (ya ulta).
    out_parts: list[str] = []
    pending_capture = False
    i = 0
    while i < len(translated):
        sep, segment = translated[i]
        if sep in ("&&", "||"):
            group = [segment]
            j = i + 1
            while j < len(translated) and translated[j][0] == "|":
                group.append(translated[j][1])
                j += 1
            if pending_capture:
                out_parts.append("$__dot_ok = $?")
            cond = "$__dot_ok" if sep == "&&" else "-not $__dot_ok"
            out_parts.append(
                f"if ({cond}) {{ {' | '.join(group)}; "
                f"$__dot_ok = $? }}")
            pending_capture = False
            i = j
            continue
        if sep == "|" and out_parts:
            out_parts[-1] = out_parts[-1] + " | " + segment
        elif sep == "&" and i == 0:
            out_parts.append("& " + segment)   # call operator
        else:
            # sep '&' yahan ';' ban jata hai (join neeche hai).
            out_parts.append(segment)
        pending_capture = True
        i += 1
    new_command = "; ".join(out_parts)
    return {"ok": True, "command": new_command, "shell": "powershell",
            "changed": new_command != original
            or shell != "powershell"}


# --- Shell V2 pack v2.1, Lane A: S0 detection + S1 transport -------------
# C1: PowerShell 5.1 primary (har Windows par hota hai), pwsh 7 opt-in
# bonus, detection sirf log ke liye. C2: ExecutionPolicy Bypass sirf
# Dot ke apne temp .ps1 par, process-scoped. C4: EncodedCommand sirf
# transport hai — card/audit/digest me hamesha plaintext (guard_text).

def detection_matrix() -> dict:
    """Kaunsa shell maujood hai (log-only, selection-order nahi)."""
    return {"found": {name: shutil.which(name)
                      for name in ("pwsh", "powershell", "cmd")},
            "preference": "powershell"}


def _powershell_exe(prefer_pwsh: bool = False) -> str:
    if prefer_pwsh and shutil.which("pwsh"):
        return "pwsh"
    if os.name == "nt":
        return "powershell"
    return "pwsh" if shutil.which("pwsh") else "powershell"


def wrap_powershell(command: str) -> str:
    """Wrapper v2.1 — 5.1-safe. Encoding try/catch me, $PSStyle guard
    ke saath, native exit code $LASTEXITCODE se propagate (fake
    success = sabse bada violation)."""
    return (
        "try { [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "$OutputEncoding=[Console]::OutputEncoding } catch {}\n"
        "if ($PSStyle) { $PSStyle.OutputRendering='PlainText' }\n"
        "$ErrorActionPreference='Stop'\n"
        f"try {{ {command} }}\n"
        "catch { [Console]::Error.WriteLine(($_ | Out-String)); "
        "exit 1 }\n"
        "if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }\n"
        "exit 0")


def transport_plan(command: str, shell: str = "powershell", *,
                   temp_dir=None, prefer_pwsh: bool = False) -> dict:
    """PowerShell command ko chalane ka plan: chhoti script
    -EncodedCommand (quoting ka bug-class khatm), lambi (>~6KB)
    temp .ps1 UTF-8 BOM + scoped Bypass + delete-after (dispose)."""
    exe = _powershell_exe(prefer_pwsh)
    script = wrap_powershell(command)
    if len(script.encode("utf-8")) <= LONG_SCRIPT_BYTES:
        b64 = base64.b64encode(script.encode("utf-16-le")).decode()
        return {"argv": [exe, "-NoLogo", "-NoProfile",
                         "-NonInteractive", "-EncodedCommand", b64],
                "cleanup": None, "dispose": lambda: None}
    folder = Path(temp_dir) if temp_dir else Path(tempfile.gettempdir())
    folder.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="dot-shell-", suffix=".ps1",
                                 dir=str(folder))
    with os.fdopen(fd, "wb") as fh:
        fh.write(script.encode("utf-8-sig"))  # BOM: 5.1 Hindi garble na kare

    def dispose():
        with contextlib.suppress(OSError):
            os.unlink(name)

    return {"argv": [exe, "-NoLogo", "-NoProfile", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-File", name],
            "cleanup": name, "dispose": dispose}


def build_argv(command: str, shell: str = "auto",
               prefer_pwsh: bool = False):
    """What to hand to Popen. ``auto`` = the command string through the
    system shell (as before), unless it is PowerShell syntax, which is
    routed to PowerShell (see resolve_shell). The others are argv
    LISTS, so the command stays one argument and is never re-parsed
    by another shell. PowerShell hamesha -EncodedCommand se jata hai
    (lambi script ka temp-file rasta run() transport_plan se leta hai)."""
    shell = (shell or "auto").lower()
    if shell not in SHELLS:
        raise ValueError(f"unknown shell {shell!r}")
    shell = resolve_shell(command, shell)
    if shell == "auto":
        return command
    if shell == "powershell":
        b64 = base64.b64encode(
            wrap_powershell(command).encode("utf-16-le")).decode()
        return [_powershell_exe(prefer_pwsh), "-NoLogo", "-NoProfile",
                "-NonInteractive", "-EncodedCommand", b64]
    if shell == "cmd":
        return ["cmd", "/c", command]
    return ["bash", "-c", command]


def guard_text(args: dict) -> str:
    """The text the guard and the gate should judge. For the plain shell
    that is the command itself; for a chosen shell it is the equivalent
    `powershell -Command "..."`, which the guard already understands, so
    the wall and the risk check see the real thing."""
    args = args or {}
    command = str(args.get("command", ""))
    shell = resolve_shell(command, str(args.get("shell") or "auto"))
    if shell in ("", "auto"):
        return command
    inner = command.replace('"', '\\"')
    if shell == "powershell":
        return f'powershell -Command "{inner}"'
    if shell == "cmd":
        return f'cmd /c "{inner}"'
    if shell == "bash":
        return f'bash -c "{inner}"'
    return command


def programs(command: str) -> str:
    """The first word of each chain step (`pytest | git`) — what ran,
    with no arguments, so nothing secret can be in it."""
    names = []
    for step in guard.split_chain(str(command or "")):
        words = step.strip().split()
        if words:
            names.append(Path(words[0].strip("\"'")).name or words[0])
    return " | ".join(names)


def cwd_refusal(settings, cwd) -> dict | None:
    """The wall for an EXPLICIT working folder: the same rule as the
    file tools, and never Dot's own data folder (a shell started there
    would see its secrets by relative name)."""
    if cwd in (None, ""):
        return None
    resolved = guard.resolve(settings.workdir, str(cwd))
    if resolved is None:
        return None
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        data = Path(settings.data_dir).resolve()
        if resolved == data or data in resolved.parents:
            return guard.protected_refusal()
    return guard.check_path(settings, resolved)


# --- live registry ---------------------------------------------------------

class _Live:
    def __init__(self, run_id: str, command: str):
        self.run_id = run_id
        self.command = command
        self.started = time.monotonic()
        self.tail = ""
        self.running = True
        self.cancel = threading.Event()
        self.proc: subprocess.Popen | None = None

    def add(self, text: str) -> None:
        self.tail = (self.tail + text)[-LIVE_TAIL_CHARS:]


_LOCK = threading.Lock()
_RUNS: OrderedDict[str, _Live] = OrderedDict()


def _register(run_id: str, command: str) -> _Live | None:
    with _LOCK:
        old = _RUNS.get(run_id)
        if old is not None and old.running:
            return None
        live = _Live(run_id, command)
        _RUNS[run_id] = live
        _RUNS.move_to_end(run_id)
        finished = [k for k, v in _RUNS.items() if not v.running]
        for k in finished[:max(0, len(finished) - _KEEP_FINISHED)]:
            _RUNS.pop(k, None)
        return live


def running_count() -> int:
    with _LOCK:
        return sum(1 for v in _RUNS.values() if v.running)


def live(run_id: str | None = None) -> dict:
    """What a running (or just finished) command has printed so far.
    No id = the most recent run."""
    with _LOCK:
        item = (_RUNS.get(run_id) if run_id
                else (next(reversed(_RUNS.values()), None) if _RUNS
                      else None))
        if item is None:
            return {"running": False, "tail": "", "run_id": run_id}
        return {"running": item.running, "tail": item.tail,
                "run_id": item.run_id, "command": item.command[:200],
                "seconds": round(time.monotonic() - item.started, 1)}


def cancel(run_id: str | None = None) -> bool:
    """Stop a running command (no id = every running one). True when
    something was running and has been told to stop."""
    with _LOCK:
        if run_id:
            one = _RUNS.get(run_id)
            targets = [one] if one is not None else []
        else:
            targets = list(_RUNS.values())
        targets = [t for t in targets if t.running]
    for t in targets:
        t.cancel.set()
    return bool(targets)


def cancel_all() -> int:
    """Stop every running command. Returns how many were told to stop."""
    with _LOCK:
        targets = [v for v in _RUNS.values() if v.running]
    for item in targets:
        item.cancel.set()
    return len(targets)


# --- killing -----------------------------------------------------------------

def _kill_tree(proc) -> None:
    """End the process AND everything it started."""
    pid = getattr(proc, "pid", None)
    if pid is None:
        return
    if os.name == "nt":
        with contextlib.suppress(Exception):
            subprocess.run(  # nosec B603 B607 — fixed taskkill argv
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, timeout=10, check=False,
                creationflags=_NO_WINDOW)
        with contextlib.suppress(Exception):
            proc.kill()
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError, PermissionError,
                                 OSError):
            os.killpg(pid, sig)
        if sig == signal.SIGTERM:
            with contextlib.suppress(Exception):
                proc.wait(timeout=0.5)


# --- the run ------------------------------------------------------------------

def _pump(stream, name: str, cap: _Capture, item: _Live, on_output) -> None:
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        try:
            chunk = stream.read(4096)
        except (OSError, ValueError):
            break
        if not chunk:
            break
        text = dec.decode(chunk) if isinstance(chunk, bytes) else chunk
        if not text:
            continue
        cap.feed(text)
        item.add(text)
        if on_output is not None:
            with contextlib.suppress(Exception):
                on_output(name, text)
    with contextlib.suppress(Exception):
        stream.close()


def scope_wall(settings, command: str, shell: str = "auto", cwd=None):
    """The scope wall (path wall + hidden-text ban) for one shell command,
    judged exactly as tools.dispatch judges it: refusal dict, or None.

    tools.dispatch runs this first, but the spawners (run() here and
    shell_envelope) are also reachable from other callers, and a command
    that goes through a system shell must never depend on the caller having
    remembered the wall (F-22). Idempotent: same check, same answer."""
    return cwd_refusal(settings, cwd) or guard.check_shell(
        settings, guard_text({"command": command, "shell": shell}),
        cwd=cwd)


def run(settings, command: str, *, cwd=None, timeout_s=None,
        shell: str = "auto", on_output=None, run_id: str | None = None,
        ) -> dict:
    """Run one command to the end (or timeout / cancel) and say exactly
    what happened. Never raises."""
    command = str(command or "").strip()
    if not command:
        return {"ok": False, "error": "command is empty"}
    # F-22: the wall runs inside the spawner too, not only in dispatch.
    wall = scope_wall(settings, command, shell, cwd)
    if wall is not None:
        return wall
    # Last defence (approval #133): koi bhi rasta yahan aaye, Windows
    # par Unix command cmd me jaakar raw error nahi degi — translate
    # hogi ya saaf refusal milega.
    normalized = normalize_windows_command(command, shell)
    if not normalized["ok"]:
        return {"ok": False, "error": normalized["error"],
                "refused_by": normalized["refused_by"]}
    command = normalized["command"]
    shell = resolve_shell(command, normalized["shell"])
    plan = None
    try:
        if shell == "powershell":
            data = getattr(settings, "data_dir", None)
            plan = transport_plan(
                command, shell,
                temp_dir=(Path(data) / "shell-tmp") if data else None,
                prefer_pwsh=bool(getattr(settings,
                                         "shell_prefer_pwsh", False)))
            argv = plan["argv"]
        else:
            argv = build_argv(command, shell)
    except ValueError:
        return {"ok": False,
                "error": f"unknown shell '{shell}' — use one of "
                         f"{', '.join(SHELLS)}"}
    if shell != "auto":
        exe = argv[0]
        if shutil.which(exe) is None:
            if plan: plan["dispose"]()
            return {"ok": False,
                    "error": f"{exe} is not available on this PC, so the "
                             f"command was not run"}

    base = Path(settings.workdir)
    try:
        asked = guard.resolve(base, str(cwd)) if cwd else base
        folder = (asked if asked is not None else base).resolve()
    except (OSError, ValueError):
        if plan: plan["dispose"]()
        return {"ok": False, "error": f"cannot use that folder: {cwd}"}
    if not folder.is_dir():
        if plan: plan["dispose"]()
        return {"ok": False,
                "error": f"the working folder does not exist or is not "
                         f"a folder: {cwd or folder}"}
    refusal = cwd_refusal(settings, cwd)
    if refusal is not None:
        if plan: plan["dispose"]()
        return refusal

    timeout = clamp_timeout(settings, timeout_s)
    run_id = run_id or f"shell-{uuid.uuid4().hex[:10]}"
    item = _register(run_id, command)
    if item is None:
        if plan: plan["dispose"]()
        return {"ok": False,
                "error": "a command with this id is already running"}

    out_cap, err_cap = _Capture(), _Capture()
    t0 = time.monotonic()
    result: dict
    try:
        flags = _NO_WINDOW | (_NEW_GROUP if os.name == "nt" else 0)
        proc = subprocess.Popen(  # nosec B602 — gated + guarded upstream
            argv, shell=isinstance(argv, str), cwd=str(folder),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0, creationflags=flags,
            start_new_session=(os.name != "nt"))
    except Exception as e:  # noqa: BLE001 — a failed start is data
        item.running = False
        if plan: plan["dispose"]()
        return {"ok": False, "error": f"cannot run command: {e}"}
    item.proc = proc
    readers = [
        threading.Thread(target=_pump, daemon=True,
                         args=(proc.stdout, "stdout", out_cap, item,
                               on_output)),
        threading.Thread(target=_pump, daemon=True,
                         args=(proc.stderr, "stderr", err_cap, item,
                               on_output)),
    ]
    for r in readers:
        r.start()

    state = "done"
    deadline = t0 + timeout
    try:
        while True:
            try:
                proc.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                pass
            if item.cancel.is_set():
                state = "cancelled"
                break
            if time.monotonic() >= deadline:
                state = "timeout"
                break
        if state != "done":
            _kill_tree(proc)
        for r in readers:
            r.join(1.0)
        if any(r.is_alive() for r in readers):
            # a leftover child still holds the pipe: end it too
            _kill_tree(proc)
            for r in readers:
                r.join(1.0)
        with contextlib.suppress(Exception):
            proc.wait(timeout=2)
    finally:
        item.running = False
        if plan: plan["dispose"]()

    stdout, cut_o = out_cap.render()
    stderr, cut_e = err_cap.render()
    combined = stdout + ("\n" if stdout and stderr else "") + stderr
    result = {
        "returncode": proc.returncode, "stdout": stdout, "stderr": stderr,
        "output": combined, "truncated": bool(cut_o or cut_e),
        "cwd": str(folder), "shell": shell, "run_id": run_id,
        "duration_s": round(time.monotonic() - t0, 2),
    }
    if state == "timeout":
        result.update(ok=False,
                      error=f"command timed out after {timeout}s")
    elif state == "cancelled":
        result.update(ok=False, cancelled=True,
                      error="command cancelled by the user")
    else:
        result["ok"] = proc.returncode == 0
        if not result["ok"]:
            # A failed chain must say WHY in one line — without an
            # error field the trace could only print "the tool
            # reported a failure" under the first step's name (cd),
            # hiding the step that actually failed (2026-12-18).
            lines = [ln.strip() for ln in
                     (stderr + "\n" + stdout).splitlines()
                     if ln.strip() and not ln.startswith("#< CLIXML")]
            result["error"] = (
                lines[-1][:200] if lines
                else f"command failed (exit {proc.returncode})")
        if not result["ok"] and re.search(
                r"requires elevation|run as administrator|"
                r"elevated privileges|access is denied.*admin",
                stderr, re.IGNORECASE):
            result["error"] = ("elevated (admin) chahiye — ye command "
                               "manual admin terminal me chalao: "
                               + command)
            result["error_class"] = "elevation"
    return result
