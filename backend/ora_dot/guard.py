"""One guard for every tool that touches the PC (v4 Phase 1).

Before this module the wall lived in two places: the file tools knew
the protected files and (since #131) another user's folder, while
`shell` ran any command text straight through, so `type <that path>`
walked round the wall. Now both doors ask the same functions:

    scope check  -> check_tool_scope (file tools) / check_shell (shell)
    risk class   -> classify: read / mutate / dangerous, parsed BEFORE
                    the command runs; unknown = mutate (fail closed)
    chain parse  -> split_chain: `a && b | c` is three steps, each
                    classified and scope-checked on its own

Honest limits (said once here, repeated in the PR): the shell check
reads the command TEXT. A path built at run time (a variable set in an
earlier step, command substitution) cannot be resolved here; commands
that hide their text (encoded / evaluated) are refused outright for
that reason, and the approval card stays the second wall.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import secret_shapes

# Files in the data folder that tools must never read, write or delete:
# the desktop token, the vault key, local.env (client secrets) and the
# database with its sidecars. The browser profile (cookies) is a folder.
_PROTECTED_NAMES = ("desktop-token", "vault.key", "local.env")
_DB_SUFFIXES = ("", "-wal", "-shm", "-journal")
_PROFILE_DIRNAME = "browser-profile"
_SHARED_PROFILES = {"public", "default", "all users", "shared"}


# -- paths -----------------------------------------------------------------

def resolve(base, path: str) -> Path | None:
    """Absolute, normalised form of ``path`` (relative to ``base``)."""
    cand = Path(str(path))
    if not cand.is_absolute():
        cand = Path(base) / cand
    try:
        return cand.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def is_protected(settings, resolved: Path) -> bool:
    try:
        data = Path(settings.data_dir).resolve()
        for name in _PROTECTED_NAMES:
            if resolved == data / name:
                return True
        # A minimal settings object may carry no db_path: the data-dir
        # names and the profile are still protected, only the db files
        # check is skipped (never an AttributeError out of the wall).
        db_path = getattr(settings, "db_path", None)
        if db_path is not None:
            db = Path(db_path).resolve()
            for suf in _DB_SUFFIXES:
                if resolved == db.with_name(db.name + suf):
                    return True
        profile = data / _PROFILE_DIRNAME
        return resolved == profile or profile in resolved.parents
    except (OSError, RuntimeError, ValueError):
        return False


def _protected_basename(settings, name: str) -> bool:
    low = str(name or "").lower()
    if low in _PROTECTED_NAMES:
        return True
    try:
        db_name = Path(settings.db_path).name.lower()
    except (AttributeError, TypeError, ValueError):
        return False
    return bool(db_name) and low in {
        db_name + suf for suf in _DB_SUFFIXES}


def foreign_account_path(settings, resolved: Path) -> bool:
    """True when ``resolved`` is inside ANOTHER account's folder.

    The user's home sits under an accounts folder (C:\\Users, /home,
    /Users). A sibling of the home there belongs to someone else on
    this PC. Everything outside that accounts folder (a project on
    D:\\, the repo) and the shared profiles stay reachable, so full
    reach is kept; only another person's profile is walled off. A home
    that is not under a Users/home folder blocks nothing.
    """
    try:
        home = Path(settings.workdir).resolve()
        accounts = home.parent
        if accounts.name.lower() not in ("users", "home"):
            return False
        rel = resolved.relative_to(accounts)
    except (OSError, RuntimeError, ValueError):
        return False
    if not rel.parts:
        return False
    first = rel.parts[0].lower()
    return first != home.name.lower() and first not in _SHARED_PROFILES


def foreign_refusal(settings) -> dict:
    return {"ok": False,
            "error": "that path is inside another user's folder on this "
                     "PC, which tools never touch. The user's own home "
                     f"folder is {settings.workdir} — work from there, "
                     "or from the project folder the user named."}


def protected_refusal() -> dict:
    return {"ok": False,
            "error": "this file is never readable or writable through "
                     "tools"}


def check_path(settings, resolved: Path | None, *,
               listing: bool = False) -> dict | None:
    """The wall, for one resolved path. ``listing`` (list_dir, dir)
    may name the data folder itself but never another user's."""
    if resolved is None:
        return None
    if not listing and is_protected(settings, resolved):
        return protected_refusal()
    # Shell V2 S4: token/vault/env/DB files are walled by NAME, not
    # only inside the data folder — `type desktop-token` or a copy
    # under another folder is the same secret. Listing a folder that
    # merely contains one stays allowed (names are not contents).
    if not listing and _protected_basename(settings, resolved.name):
        return protected_refusal()
    if foreign_account_path(settings, resolved):
        return foreign_refusal(settings)
    return None


def check_tool_scope(settings, name: str, args: dict) -> dict | None:
    """Scope check for the file tools (read/write/delete/list)."""
    if name not in ("read_file", "write_file", "delete_file", "list_dir"):
        return None
    args = args or {}
    paths = args.get("paths") or (
        [args["path"]] if args.get("path") else [])
    for p in paths:
        refusal = check_path(
            settings, resolve(settings.workdir, str(p)),
            listing=(name == "list_dir"))
        if refusal is not None:
            return refusal
    return None


# -- chain parsing ----------------------------------------------------------

def split_chain(command: str) -> list[str]:
    """Split on && || ; | & and newlines outside quotes. ``2>&1`` is
    a redirection, not a separator. Empty steps are dropped."""
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    text = str(command or "")
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in ";|&\n":
            if ch == "&" and buf and buf[-1] == ">":
                buf.append(ch)                     # 2>&1
            else:
                step = "".join(buf).strip()
                if step:
                    parts.append(step)
                buf = []
                while i + 1 < n and text[i + 1] == ch and ch in "&|":
                    i += 1                         # && ||
        else:
            buf.append(ch)
        i += 1
    step = "".join(buf).strip()
    if step:
        parts.append(step)
    return parts


_TOKEN_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'|(\S+)')

_WRAPPERS = (
    re.compile(r"^\s*cmd(?:\.exe)?\s+(?:/\w+\s+)*?/[ck]\s+(.*)$",
               re.IGNORECASE | re.DOTALL),
    re.compile(r"^\s*(?:powershell|pwsh)(?:\.exe)?\s+(?:-\w+\s+)*?"
               r"-c(?:ommand)?\s+(.*)$", re.IGNORECASE | re.DOTALL),
    re.compile(r"^\s*(?:bash|sh|zsh)\s+(?:-\w+\s+)*?-c\s+(.*)$",
               re.IGNORECASE | re.DOTALL),
)


def _unwrap(step: str) -> str | None:
    """The command text inside `cmd /c "..."`, `powershell -Command
    "..."`, `bash -c '...'`, or None when the step is not a wrapper."""
    for rx in _WRAPPERS:
        m = rx.match(step)
        if m:
            payload = m.group(1).strip()
            if (len(payload) >= 2 and payload[0] == payload[-1]
                    and payload[0] in "\"'"):
                payload = payload[1:-1]
            return payload
    return None


def _tokens(step: str) -> list[str]:
    return [a or b or c for a, b, c in _TOKEN_RE.findall(step)]


# -- risk class ----------------------------------------------------------------

_DANGEROUS = {
    "del", "erase", "rmdir", "rd", "rm", "remove-item", "ri", "format",
    "diskpart", "shutdown", "restart-computer", "stop-computer",
    "taskkill", "stop-process", "kill", "pkill", "mkfs", "dd", "sudo",
    "cipher", "takeown", "icacls", "attrib",
}
_READ = {
    "dir", "ls", "type", "cat", "more", "less", "head", "tail", "echo",
    "where", "which", "pwd", "cd", "chdir", "pushd", "popd", "gc",
    "get-content", "get-childitem", "gci", "findstr", "grep", "rg", "wc",
    "sort", "whoami", "hostname", "date", "ver", "tree", "cls", "clear",
    "write-output", "write-host", "select-string", "sls",
    "get-location", "test-path", "format-table", "format-list",
    # D (2026-12-17, log #104/105): read-only haal-check bina card.
    # Sirf dekhne wale: process/port list aur pipeline chhantni.
    "get-process", "gps", "select-object", "where-object",
    "foreach-object",
    "netstat", "tasklist",
}
# ollama ke sirf dekhne wale subcommand read hain; run/rm/pull
# code chalata / badalta hai — card ke saath hi rahega. pytest /
# npm test bhi code chalata hai, kabhi read-free nahi.
_OLLAMA_READ = {"list", "ps", "show", "--version", "version",
                "--help", "-h", "help"}
# Where-Object { ... } ke andar chhupa badlaav read nahi banta.
_BRACE_MUTATE = re.compile(
    r"(?i)\b(?:(?:set|new|remove|start|stop|invoke|out|add|clear)-"
    r"[a-z]+|write-(?!host\b|output\b|debug\b|verbose\b|"
    r"information\b)[a-z]+)\b")
_GIT_READ = {"status", "log", "diff", "show", "rev-parse", "ls-files",
             "blame", "describe", "shortlog", "reflog"}
_GIT_DANGEROUS = {"push", "clean", "gc", "prune", "filter-branch"}
_RANK = {"read": 0, "mutate": 1, "dangerous": 2}
_REDIR_OK = re.compile(r"\d?>>?\s*(?:&\d|nul\b|/dev/null)", re.IGNORECASE)


def _first_word(step: str) -> tuple[str, list[str]]:
    toks = _tokens(step)
    if not toks:
        return "", []
    word = re.split(r"[\\/]", toks[0])[-1].lower()
    word = word.removesuffix(".exe")
    return word, toks[1:]


def _has_redirect(step: str) -> bool:
    bare = re.sub(r'"[^"]*"|\'[^\']*\'', "", step)
    bare = _REDIR_OK.sub("", bare)
    return ">" in bare


def _classify_step(step: str, depth: int) -> str:
    inner = _unwrap(step) if depth < 4 else None
    if inner is not None:
        return classify(inner, _depth=depth + 1)
    word, args = _first_word(step)
    if not word:
        return "read"
    low = [a.lower() for a in args]
    if word in _DANGEROUS:
        return "dangerous"
    if word == "reg" and low[:1] == ["delete"]:
        return "dangerous"
    if word == "git":
        sub = next((a for a in low if not a.startswith("-")), "")
        if sub in _GIT_DANGEROUS or (
                sub in ("reset", "checkout", "restore", "switch")
                and any(a in ("--hard", "--force", "-f", "--") for a in low)
        ) or (sub == "branch" and any(a in ("-d", "-D", "--delete")
                                      for a in low)):
            return "dangerous"
        if _has_redirect(step):
            return "mutate"
        if sub in _GIT_READ or (
                sub in ("branch", "remote", "tag", "stash")
                and not [a for a in low[1:] if not a.startswith("-")]
                and sub != "stash"):
            return "read"
        return "mutate"
    if word == "ollama":
        sub = low[0] if low else ""
        if sub in _OLLAMA_READ and not _has_redirect(step):
            return "read"
        return "mutate"
    if word in _READ:
        # Shell V2 S4: an environment dump is never read-free — it
        # prints every secret the process holds. Card + masking.
        if any(a.startswith("env:") or a == "env" for a in low):
            return "mutate"
        if _has_redirect(step):
            return "mutate"
        # Pipeline scriptblock ke andar ka badlaav chhupa nahi rahega:
        # Where-Object { Stop-Process } read nahi hai.
        brace = re.search(r"\{(.*)\}", step, re.DOTALL)
        if brace:
            inner = brace.group(1).lower()
            inner_words = set(re.findall(r"[a-z][a-z0-9-]*", inner))
            if inner_words & _DANGEROUS:
                return "dangerous"
            if _BRACE_MUTATE.search(inner):
                return "mutate"
        return "read"
    return "mutate"


_SUBSTITUTION = re.compile(r"\$\(|`|[<>]\(|\$\{")


def classify(command: str, _depth: int = 0) -> str:
    """read / mutate / dangerous. The worst step of a chain wins;
    anything not on the read list is at least `mutate`."""
    # A second command hidden inside the first ($(..), `..`, <(..),
    # ${..}) is never "read": it needs a card, which shows it whole.
    # $($_.FullName) is not a hidden command — it prints a property
    # of the pipeline item a listing already produced.
    text = re.sub(r"\$\(\s*\$(?:_|PSItem)\b[^)]*\)", "",
                  str(command or ""))
    worst = "mutate" if _SUBSTITUTION.search(text) else "read"
    for step in split_chain(command):
        risk = _classify_step(step, _depth)
        if _RANK[risk] > _RANK[worst]:
            worst = risk
    return worst


def _split_with_seps(command: str) -> list[tuple[str, str]]:
    """[(step, separator_before)] — split_chain that remembers HOW
    steps were joined, so a pipeline is never torn apart."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    quote = ""
    sep = ""
    text = str(command or "")
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in ";|&\n":
            if ch == "&" and buf and buf[-1] == ">":
                buf.append(ch)                     # 2>&1
            else:
                step = "".join(buf).strip()
                if step:
                    out.append((step, sep))
                buf = []
                sep = ch
                while i + 1 < n and text[i + 1] == ch and ch in "&|":
                    sep += ch
                    i += 1                         # && ||
        else:
            buf.append(ch)
        i += 1
    step = "".join(buf).strip()
    if step:
        out.append((step, sep))
    return out


def split_batch(command) -> dict | None:
    """Shell V2 C5: a mixed read+write batch splits — read-only steps
    run free, write steps get their own card. Only a read PREFIX
    followed by a write SUFFIX splits, and only across ; && || or
    newline joins: a pipeline feeds data between steps and an
    interleaved order would change meaning, so those return None
    (the whole command keeps one card, as before)."""
    parts = _split_with_seps(str(command or ""))
    if len(parts) < 2:
        return None
    if any(sep == "|" for _, sep in parts[1:]):
        return None
    risks = [classify(step) for step, _ in parts]
    first_write = next((i for i, r in enumerate(risks) if r != "read"),
                       None)
    if first_write in (None, 0):
        return None
    if any(r == "read" for r in risks[first_write:]):
        return None

    def join(chunk):
        text = chunk[0][0]
        for step, sep in chunk[1:]:
            sep = sep or ";"
            text += (f"{sep} {step}" if sep in (";", "\n")
                     else f" {sep} {step}")
        return text

    read_chunk, write_chunk = parts[:first_write], parts[first_write:]
    return {"read_steps": [s for s, _ in read_chunk],
            "write_steps": [s for s, _ in write_chunk],
            "read_command": join(read_chunk),
            "write_command": join(write_chunk)}


# -- shell scope -----------------------------------------------------------------

_OBFUSCATED = re.compile(
    r"(?:\b(?:powershell|pwsh)(?:\.exe)?\b[^|&;\n]*?\s-e(?:nc\w*)?(?:\s|$))"
    r"|frombase64string|\binvoke-expression\b|\biex\b|\beval\b"
    r"|base64\s+(?:-d\b|--decode)|certutil\b[^|&;\n]*-decode",
    re.IGNORECASE)

_ENV_RE = re.compile(
    r"%(\w+)%|\$\{(\w+)\}|\$env:(\w+)|\$(\w+)", re.IGNORECASE)
_CD_WORDS = {"cd", "chdir", "pushd", "set-location", "sl"}


def hides_text_refusal() -> dict:
    return {"ok": False,
            "error": "that command hides what it does (encoded or "
                     "evaluated text), so it cannot be checked. Write "
                     "the command out plainly."}


def _expand(token: str) -> str:
    def sub(m: re.Match) -> str:
        name = next(g for g in m.groups() if g)
        # Windows env names are case-insensitive and $HOME is a
        # PowerShell automatic variable, not an env var: without
        # this, `Get-ChildItem $HOME\project` looked like an
        # uncheckable run-time path (screenshot 2026-12-18 20:31).
        env = {k.lower(): v for k, v in os.environ.items()}
        if name.lower() in ("_", "psitem"):
            # Pipeline automatic variable hai, env var nahi —
            # expand karne se $_\..\secret jaisa traversal token
            # dynamic hi nahi lagta tha aur wall se nikal jata tha.
            return m.group(0)
        if name.lower() == "home":
            return (env.get("home") or env.get("userprofile")
                    or os.path.expanduser("~"))
        return env.get(name.lower(), m.group(0))
    return _ENV_RE.sub(sub, os.path.expanduser(token))


_DYNAMIC = re.compile(r"\$\(|`|\$\{|\$[A-Za-z_]|%[A-Za-z_]\w*%")
_PATHISH = re.compile(r"[\\/]|\.\.")
_PIPELINE_ITEM = re.compile(r"\$\(?\s*\$?(?:_|psitem)\b", re.IGNORECASE)


def run_time_path_refusal(token: str = "") -> dict:
    var = re.search(r"\$[A-Za-z_]\w*", token or "")
    name = f" ({var.group(0)})" if var else ""
    return {"ok": False,
            "error": "that command builds a path at run time"
                     f"{name}, which cannot be checked. Do not "
                     "build paths from variables and do not loop "
                     "over a variable list of folders. Write each "
                     "path out in full as a literal, one command "
                     "per folder, joined with ; — for example: "
                     "Get-ChildItem 'C:\\Users\\<user>\\project\\"
                     "engine'; Get-ChildItem 'C:\\Users\\<user>\\"
                     "project\\docs'"}


_ASSIGN_RE = re.compile(r"\$([A-Za-z_]\w*)\s*(\+?=)\s*")
_LITERAL_RE = re.compile(r"'([^'$]*)'|\"([^\"$]*)\"")


def _literal_assignments(command: str) -> dict[str, list[str]]:
    """Variables whose EVERY assignment in this command is a plain
    literal string (or @(...) array of them): `$dirs = 'C:\\a'`,
    `$dirs = @('C:\\a', 'C:\\b')`. Their value is known before the
    command runs, so a path built from them CAN be checked —
    refusing it (2026-12-18 23:17, $dirs) only taught the model
    nothing. Any non-literal assignment (`$d = Get-Content ...`,
    `$d = $other[0]`, `$d += $x`) poisons the variable: it drops
    out and paths built from it stay refused."""
    out: dict[str, list[str]] = {}
    poisoned: set[str] = set()
    text = str(command or "")
    for m in _ASSIGN_RE.finditer(text):
        name, op = m.group(1).lower(), m.group(2)
        rest = text[m.end():]
        # RHS runs to the next top-level ; | or newline.
        rhs = re.split(r"[;|\n]", rest, maxsplit=1)[0].strip()
        literals: list[str] | None = None
        if rhs.startswith("@(") and rhs.endswith(")"):
            inner = rhs[2:-1]
            found = [a or b for a, b in _LITERAL_RE.findall(inner)]
            leftover = _LITERAL_RE.sub("", inner).replace(",", "")
            if found and not leftover.strip():
                literals = found
        else:
            one = _LITERAL_RE.fullmatch(rhs)
            if one:
                literals = [one.group(1) or one.group(2) or ""]
        if literals is None or name in poisoned:
            poisoned.add(name)
            out.pop(name, None)
        elif op == "+=" and name in out:
            out[name] = out[name] + literals
        elif op == "+=":
            poisoned.add(name)      # append to an unknown start
            out.pop(name, None)
        else:
            out[name] = literals
    return out


def _dynamic_expansions(token: str,
                        literals: dict[str, list[str]]
                        ) -> list[str] | None:
    """Every literal string a dynamic path token can mean, when
    all its variables are literal-assigned; None when any part is
    truly run-time (command substitution, unknown variable)."""
    t = token.strip().strip("\"'")
    if "$(" in t or "`" in t:
        return None
    names = [n.lower() for n in re.findall(r"\$([A-Za-z_]\w*)", t)]
    if not names or any(n not in literals for n in names):
        return None
    out = [t]
    for name in dict.fromkeys(names):
        nxt = []
        for base in out:
            for value in literals[name]:
                nxt.append(re.sub(rf"\${name}\b", value.replace(
                    "\\", "\\\\"), base, flags=re.IGNORECASE))
        out = nxt
        if len(out) > 32:           # array explosion: refuse
            return None
    return out


_TRAVERSAL = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")
_PIPELINE_VARS = {"_", "psitem"}


def _pipeline_derived_vars(command: str,
                           literals: dict[str, list[str]]
                           ) -> set[str]:
    """Variables whose EVERY assignment comes only from the pipeline
    item itself: `$p = $_.FullName`, `$name = $_.Name`,
    `$p = Join-Path $_.FullName 'engine'`, `"$base\\$name"` chains.

    2026-12-18 23:37 red: `(Get-ChildItem ... | ForEach-Object
    { $p = $_.FullName; Get-Content $p\\x.py })` refused as a
    run-time path, halanke source listing pehle hi wall se guzar
    chuki thi aur $p usi ke andar ka path hai. Aisi variable read
    step me $_ jaisi hi hai. Koi aur assignment (`$p = Get-Content
    ...`, `$p += ...`, `..` traversal wala RHS) variable ko poison
    kar deta hai — phir refusal barkarar."""
    derived: set[str] = set()
    poisoned: set[str] = set()
    text = str(command or "")
    for m in _ASSIGN_RE.finditer(text):
        name, op = m.group(1).lower(), m.group(2)
        rest = text[m.end():]
        rhs = re.split(r"[;|\n]", rest, maxsplit=1)[0].strip()
        rhs = rhs.rstrip("}").strip()
        names = [n.lower() for n in
                 re.findall(r"\$([A-Za-z_]\w*)", rhs)]
        # Quoted literals aur variable/property hisse hatao; peeche
        # sirf Join-Path, uske flags, bracket/comma bache to RHS
        # pipeline se hi bana hai, koi chhupa command nahi.
        skeleton = _LITERAL_RE.sub("", rhs)
        skeleton = re.sub(r"\$[A-Za-z_]\w*(?:\.\w+)*", "", skeleton)
        skeleton = re.sub(r"(?i)\bjoin-path\b|-(?:path|childpath)\b",
                          "", skeleton)
        ok = (op == "=" and name not in poisoned
              and not _TRAVERSAL.search(rhs) and "`" not in rhs
              and any(n in _PIPELINE_VARS or n in derived
                      for n in names)
              and all(n in _PIPELINE_VARS or n in derived
                      or n in literals for n in names)
              and not re.search(r"[A-Za-z]", skeleton))
        if ok:
            derived.add(name)
        else:
            poisoned.add(name)
            derived.discard(name)
    return derived


def _is_pipeline_path(token: str, literals: dict[str, list[str]],
                      derived: set[str]) -> bool:
    """Dynamic path token jo sirf pipeline item / usse bane
    variable / literal variable se bana hai, bina `..` traversal
    ke. Source listing wall-checked hai, isliye read step me ye
    $_ wali chhoot ke layak hai; mutate step par nahi."""
    t = token.strip().strip("\"'")
    if _TRAVERSAL.search(t) or "`" in t:
        return False
    # $($_.FullName) / $($p) property print hai, chhupa command
    # nahi; koi aur $(...) bache to run-time hi hai.
    t = re.sub(r"\$\(\s*\$[A-Za-z_]\w*(?:\.\w+)*\s*\)", "", t)
    if "$(" in t:
        return False
    names = [n.lower() for n in re.findall(r"\$([A-Za-z_]\w*)", t)]
    return bool(names) and \
        any(n in _PIPELINE_VARS or n in derived for n in names) and \
        all(n in _PIPELINE_VARS or n in derived or n in literals
            for n in names)


def _is_dynamic_path(token: str) -> bool:
    """A path-like token that still holds an unresolved variable or a
    command substitution after expansion: its real value only exists
    when the command runs, so the wall cannot judge it."""
    t = _expand(token.strip())
    return bool(_DYNAMIC.search(t) and _PATHISH.search(t))


def _variants(token: str) -> list[str]:
    """The strings a token may mean: as written, and (on posix, where
    a Windows path is typed with backslashes) with / for \\."""
    t = _expand(token.strip())
    t = re.sub(r"^(?:\d?[<>]+\s*)+", "", t)            # <x  >x  2>x
    out = [t] if t else []
    if "\\" in t and os.sep == "/":
        out.append(t.replace("\\", "/"))
    return out


def _scope_step(settings, step: str, cwd: Path, depth: int,
                literals: dict[str, list[str]] | None = None,
                derived: set[str] | None = None
                ) -> tuple[dict | None, Path]:
    inner = _unwrap(step) if depth < 4 else None
    if inner is not None:
        return _scope_text(settings, inner, cwd, depth + 1,
                           literals, derived)
    word, args = _first_word(step)
    # A read-only pipeline printing each item it was handed
    # (`Get-ChildItem ... | ForEach-Object { Write-Host
    # $($_.FullName) }`) builds no path of its own: $_ is the
    # listing's own output, already scope-checked at the source.
    # Refusing it blocked plain listings (2026-12-18 20:31). A
    # mutate step with the same shape stays refused below.
    kind = classify(step)
    read_step = kind == "read"
    mutating = kind in ("mutate", "dangerous")
    seen: set[str] = set()
    for tok in _tokens(step):
        # #415 regression: `$_` stopped expanding to an env value, so a
        # separator-free `$($_.FullName)` no longer looked path-like and
        # `Remove-Item $($_.FullName)` slipped past. A mutating step's
        # pipeline-item path is a run-time path: refuse it.
        if mutating and _PIPELINE_ITEM.search(tok):
            return run_time_path_refusal(tok), cwd
        if _is_dynamic_path(tok):
            if read_step and _is_pipeline_path(
                    tok, literals or {}, derived or set()):
                continue
            expansions = _dynamic_expansions(tok, literals or {})
            if expansions is None:
                return run_time_path_refusal(tok), cwd
            # Literal-assigned variable: har mumkin path wahi
            # wall se guzrega jo literal path guzarta hai.
            for cand in expansions:
                for variant in _variants(cand):
                    refusal = check_path(
                        settings, resolve(cwd, variant),
                        listing=word in ("dir", "ls",
                                         "get-childitem", "gci",
                                         "tree"))
                    if refusal is not None:
                        return refusal, cwd
            continue
        for cand in _variants(tok):
            if cand in seen:
                continue
            seen.add(cand)
            resolved = resolve(cwd, cand)
            refusal = check_path(settings, resolved, listing=word in (
                "dir", "ls", "get-childitem", "gci", "tree"))
            if refusal is not None:
                return refusal, cwd
    if word in _CD_WORDS:
        target = next((a for a in args
                       if not a.startswith("-")
                       and not re.fullmatch(r"/[a-zA-Z]", a)), None)
        if target:
            for cand in _variants(target):
                resolved = resolve(cwd, cand)
                if resolved is not None:
                    cwd = resolved
                    break
    return None, cwd


def _scope_text(settings, command: str, cwd: Path, depth: int,
                literals: dict[str, list[str]] | None = None,
                derived: set[str] | None = None
                ) -> tuple[dict | None, Path]:
    literals = {**(literals or {}),
                **_literal_assignments(command)}
    derived = (derived or set()) | _pipeline_derived_vars(
        command, literals)
    for step in split_chain(command):
        refusal, cwd = _scope_step(settings, step, cwd, depth,
                                   literals, derived)
        if refusal is not None:
            return refusal, cwd
    return None, cwd


def check_shell(settings, command: str, cwd=None) -> dict | None:
    """Scope check for a shell command: refusal dict, or None.

    Every step of a chain (and the text inside cmd /c, powershell
    -Command, bash -c) is resolved against the working folder as it
    would be after any earlier `cd`, and held to the same wall as the
    file tools."""
    command = str(command or "")
    if not command.strip():
        return None
    if _OBFUSCATED.search(command):
        return hides_text_refusal()
    start = resolve(settings.workdir, str(cwd)) if cwd else None
    cwd = start or Path(settings.workdir).resolve()
    refusal, _ = _scope_text(settings, command, cwd, 0)
    return refusal


def describe_command(command: str) -> str:
    """Card text: the WHOLE command, plus each chain step on its own
    line when there is more than one."""
    command = str(command or "")
    steps = split_chain(command)
    text = f"Run command: {command}"
    if len(steps) > 1:
        text += "\n" + "\n".join(
            f"{i}) {s}" for i, s in enumerate(steps, 1))
    return text


# -- secret masking in tool OUTPUT -------------------------------------------------
# audit.redact only masks the audit log. A secret in a tool result went
# straight to the model, the chat history and the screen. Everything a
# tool returns now passes through here first.

_SECRET_ENV_NAME = re.compile(
    r"(?i)(token|secret|password|passwd|api[_-]?key|private[_-]?key"
    r"|credential)")
_MIN_SECRET_LEN = 8
_SECRET_SHAPES = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
               r"-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
               r"\.[A-Za-z0-9_-]{8,}"),
)
_BEARER_TOKEN = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{20,}")
REDACTED = "[REDACTED]"
_MAX_DEPTH = 40


def _secret_values(settings) -> list[str]:
    """The secrets this PC holds: the token file, the vault key, and
    any environment value whose name says token/secret/password/key."""
    vals: set[str] = set()
    if settings is None:
        # No settings (proactive chat copy): token shapes and env
        # secrets still mask; there is no data dir to read.
        for k, v in os.environ.items():
            if _SECRET_ENV_NAME.search(k) and len(v.strip()) >= _MIN_SECRET_LEN:
                vals.add(v.strip())
        return sorted(vals, key=len, reverse=True)
    data = Path(settings.data_dir)
    for name in ("desktop-token", "vault.key"):
        try:
            raw = (data / name).read_bytes().decode("utf-8", "ignore")
        except OSError:
            continue
        raw = raw.strip()
        if len(raw) >= _MIN_SECRET_LEN:
            vals.add(raw)
    for k, v in os.environ.items():
        if _SECRET_ENV_NAME.search(k) and len(v.strip()) >= _MIN_SECRET_LEN:
            vals.add(v.strip())
    return sorted(vals, key=len, reverse=True)


def _mask_text(text: str, values: list[str], pairs: bool = True) -> str:
    if not text:
        return text
    for v in values:
        if v in text:
            text = text.replace(v, REDACTED)
    for rx in _SECRET_SHAPES:
        text = rx.sub(REDACTED, text)
    text = _BEARER_TOKEN.sub(lambda m: m.group(1) + REDACTED, text)
    return secret_shapes.mask(text, pairs=pairs)


def mask_secrets(settings, text: str) -> str:
    """``text`` with every known secret and token-shaped string
    replaced by [REDACTED]. Ordinary text passes through unchanged."""
    return _mask_text(str(text) if text is not None else text,
                      _secret_values(settings))


def redact_stored(db, settings) -> dict:
    """AR-3: clean rows that already hold a cookie or key=value secret —
    approval results, chat messages, audit details. Only rows that
    change are written. The report (counts only, never a value) goes to
    the audit log; nothing is cleaned silently."""
    values = _secret_values(settings)
    counts = {"approvals": 0, "messages": 0, "audit_events": 0}
    # Fixed statements per table (no SQL built from text).
    plan = (
        ("approvals",
         "SELECT id, result_json AS v FROM approvals",
         "UPDATE approvals SET result_json = ? WHERE id = ?"),
        ("messages",
         "SELECT id, content AS v FROM messages",
         "UPDATE messages SET content = ? WHERE id = ?"),
        ("audit_events",
         "SELECT id, detail AS v FROM audit_events",
         "UPDATE audit_events SET detail = ? WHERE id = ?"),
    )
    for key, select_sql, update_sql in plan:
        for row in db.query(select_sql):
            old = row["v"]
            if not isinstance(old, str) or not old:
                continue
            new = _mask_text(old, values)
            if new != old:
                db.execute(update_sql, (new, row["id"]))
                counts[key] += 1
    if any(counts.values()):
        from . import audit
        audit.log_event(
            db, actor="ora-dot", kind="security", action="redact-stored",
            target="stored rows",
            detail=(f"cleaned {counts['approvals']} approval result(s), "
                    f"{counts['messages']} message(s), "
                    f"{counts['audit_events']} audit row(s)"),
            status="ok")
    return counts


def mask_result(settings, obj, pairs: bool = True):
    """A masked COPY of a tool result (dict / list / tuple / str);
    other types pass through. Cycles and absurd nesting are cut, not
    followed."""
    values = _secret_values(settings)

    def walk(o, depth: int, path: frozenset):
        if isinstance(o, str):
            return _mask_text(o, values, pairs)
        if not isinstance(o, (dict, list, tuple)):
            return o
        if depth > _MAX_DEPTH:
            return "[too deeply nested]"
        if id(o) in path:
            return "[cycle]"
        inner = path | {id(o)}
        if isinstance(o, dict):
            return {k: walk(v, depth + 1, inner) for k, v in o.items()}
        seq = [walk(v, depth + 1, inner) for v in o]
        return tuple(seq) if isinstance(o, tuple) else seq

    return walk(obj, 0, frozenset())
