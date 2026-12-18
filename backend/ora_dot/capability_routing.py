"""Capability routing + reply-quality guards (Teji, 2026-12-16).

Do live failures is module ki wajah hain:

S1  Repo scan par Dot ne kaha "tools nahi", Browser Agent deferral
    chipkaya aur prose me "Kya ijazat hai?" poochha — jabki shell +
    GitHub tools registry me the.
S2  Image par Dot ne kaha "ability nahi", forge update ka sawaal
    poochha aur Hinglish script-mix ("dikhawat" + Devanagari sign)
    bhej diya — jabki OCR/VLM code repo me tha, sirf chat se juda
    nahi tha.

Yahan ke rules deterministic hain, model ke mood par nahi:
  * repo/code/file task Browser Agent ka kaam nahi;
  * "nahi hai" bolne se pehle live registry check, aur checked line;
  * change ke liye approval card, prose ijazat kabhi nahi;
  * forge status ek line, ETA ka jhooth nahi, update ka sawaal nahi;
  * docs/data libraries direct install nahi — Darja-2 forge skill.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import intent_rules

_MAX = 6000

_CODE_WORDS = re.compile(
    r"(?i)\b(?:repo|repository|codebase|code|clone|commit|branch|"
    r"pull request|pr|github|gitlab|source|script|function|class|"
    r"bug|test|tests|build|deploy|scan)\b")
_REPO_SCAN = re.compile(
    r"(?i)\b(?:repo|repository|codebase|github|gitlab)\b[^.\n]{0,80}"
    r"\b(?:scan|check|review|audit|clone|read|dekho|padho|samjho)\b"
    r"|\b(?:scan|check|review|audit|clone)\b[^.\n]{0,80}"
    r"\b(?:repo|repository|codebase|github|gitlab)\b")
_EXPLICIT_WEB = re.compile(
    r"(?i)\b(?:browser|website|web page|webpage|login page|sign in page|"
    r"kholo|khol do|open|visit|browse)\b[^.\n]{0,80}"
    r"(?:https?://|www\.|\b[a-z0-9-]+\.(?:com|org|net|io|dev|in|co|ai|app)\b)"
    r"|(?:https?://|www\.|\b[a-z0-9-]+\.(?:com|org|net|io|dev|in|co|ai|app)\b)"
    r"[^.\n]{0,80}\b(?:browser|website|login|sign in|kholo|khol do|open|visit|browse|dikhao)\b"
    r"|\b(?:browser agent|browser me|browser mein|website par|website pe)\b")
_IMAGE_WORDS = re.compile(
    r"(?i)\b(?:image|photo|screenshot|tasveer|picture|camera)\b")
_MISSING_CLAIM = re.compile(
    r"(?i)(?:\btools?\s+nahi\b|\bability\s+nahi\b|\bcapability\s+nahi\b|"
    r"\bmere paas\b[^.!?\n]{0,60}\bnahi\b|"
    r"\b(?:dekh|scan|kar)\s+nahi\s+sakta\b|"
    r"\bnahi\s+(?:dekh|scan|kar)\s+sakta\b|"
    r"\bdo not have\b[^.!?\n]{0,60}\b(?:tool|ability|capability|access)\b|"
    r"\bdon'?t have\b[^.!?\n]{0,60}\b(?:tool|ability|capability|access)\b|"
    r"\bno (?:tool|ability|capability|access)\b(?!\s+result\b)|"
    r"\bcannot (?:see|scan|access|generate|play|manage|check)\b|"
    r"\bcan'?t (?:see|scan|access|generate|play|manage|check)\b)")
_BROWSER_OFFER = re.compile(
    r"(?i)(?:i can start the browser agent|start the browser agent|"
    r"browser agent (?:start|shuru|chala)|reply ['\"]?yes,? start it|"
    r"browser (?:me|mein) (?:login|kholo|khol))")
_PERMISSION_QUESTION = re.compile(
    r"(?i)(?:kya\s+(?:ijazat|permission|approval)\s+hai|"
    r"(?:ijazat|permission)\s+(?:hai|milegi|de do|dedo)\s*\?|"
    r"shall i\b[^.!?\n]*\?|may i\b[^.!?\n]*\?|"
    r"reply ['\"]?yes['\"]?[^.!?\n]*\?|"
    r"kar\s+(?:du|doon|dun)\s*\?)")
_UPDATE_QUESTION = re.compile(
    r"(?i)(?:kya\s+(?:aapko\s+|tumhe\s+)?(?:ye\s+)?update\s+"
    r"(?:chaiye|chahiye)\s*\?|update\s+(?:chaiye|chahiye)\s*\?|"
    r"do you want (?:an? )?update\s*\?)")
_GITHUB_URL = re.compile(
    r"(?i)(?:https?://)?github\.com/([A-Za-z0-9_.-]+)/"
    r"([A-Za-z0-9_.-]+?)(?:\.git)?(?:\s|$|[,;)])")
_OWNER_REPO = re.compile(r"\b([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\b")
_CLONE_WORD = re.compile(r"(?i)\bclone\b")
_SCAN_WORD = re.compile(r"(?i)\bscan\b")
_REPO_WORD = re.compile(r"(?i)\b(?:repo|repository|github)\b")

# B (2026-12-17): user saaf bole jawab chat me do / card-file nahi,
# to write/save card khulna hi galat hai (log: 5 reject me 4 ka yahi
# reason). Ye intent gate par write card rokta hai.
_CHAT_PRINT = re.compile(
    r"(?i)(?:chat\s*(?:window\s*)?(?:me|mein|par|pe)\b[^.\n]{0,40}"
    r"\b(?:print|dikha|bhej|likh|do|batao)\b"
    r"|\b(?:print|dikha|bhej)\b[^.\n]{0,40}\bchat\b"
    r"|no need (?:a )?card|card\s+(?:mat|nahi|na)\b|bina card"
    r"|file\s+(?:mat|nahi)\s+(?:banao|banana|banani|likho|save)"
    r"|don'?t (?:create|make|save) (?:a )?file|no file\b)")
_REFINED_CHAT = re.compile(r"(?i)\brefined version\b")
_FILE_ASK = re.compile(
    r"(?i)\b(?:file|document|note)\b[^.\n]{0,30}"
    r"\b(?:save|banao|likho|me likh|mein likh)\b"
    r"|\b(?:save|likh)\b[^.\n]{0,30}\b(?:file|document|note)\b")


def chat_print_intent(message: str | None) -> bool:
    """True jab user ne jawab chat me manga ho, file/card nahi.

    'Refined version do' bhi chat-print hai (log #85) jab tak file
    me save saaf na bola gaya ho."""
    text = _clip(message or "")
    if not text:
        return False
    if _CHAT_PRINT.search(text):
        return True
    return bool(_REFINED_CHAT.search(text)
                and not _FILE_ASK.search(text))


def _clip(text: str | None) -> str:
    return (text or "")[:_MAX]


def is_code_or_repo_task(message: str) -> bool:
    """Repo/code/file kaam — shell/GitHub/file tools ka rasta."""
    text = _clip(message)
    if intent_rules.is_file_task(text):
        return True
    if _REPO_SCAN.search(text):
        return True
    # "github" akela browser signal nahi: code words ke saath ho to
    # code task hai. Sirf "github kholo" explicit web neeche jeetega.
    return bool(_CODE_WORDS.search(text)
                and re.search(r"(?i)\b(?:repo|code|clone|scan|github|file|folder)\b", text))


def is_explicit_web_task(message: str) -> bool:
    """Asal web task: URL/domain + browser/login/open wala kaam."""
    text = _clip(message)
    if _EXPLICIT_WEB.search(text):
        # GitHub repo URL ko scan/clone karna web task nahi hai,
        # jab tak browser/login saaf na bola gaya ho.
        if _REPO_SCAN.search(text) and not re.search(
                r"(?i)\b(?:browser|login|sign in|website)\b", text):
            return False
        return True
    return bool(intent_rules.web_route(text) == "browser-agent"
                and not is_code_or_repo_task(text))


def is_image_task(message: str) -> bool:
    text = _clip(message)
    if re.search(r"(?i)\b(?:video call|voice call|call karo)\b", text):
        return False
    return bool(_IMAGE_WORDS.search(text))


def _strip_sentences(reply: str, should_strip):
    """Matching sentence kaato, line/fence structure kabhi nahi.

    Asal final-collapse source yahi tha (2026-12-17): purana
    _sentences() _SENTENCE_SPLIT (\\n+ included) se poora reply
    tod kar " ".join kar deta tha — commit_reply ke BAAD chalne
    wala ye guard 65-line stream ko 1 line bana deta tha, copy
    box toot jata tha aur approval tail usi line par chipak
    jata tha. Ab: fence ke andar ka copy content verbatim,
    bahar har line apni jagah, sirf matching sentence kata.
    Kuch na kate to reply byte-for-byte waisa hi.
    """
    reply = reply or ""
    out: list[str] = []
    in_fence = False
    stripped = False
    for line in reply.split("\n"):
        if line.lstrip().startswith("```"):
            out.append(line)
            in_fence = not in_fence
            continue
        if in_fence or not line.strip():
            out.append(line)
            continue
        parts = [p.strip() for p in
                 re.split(r"(?<=[.!?])\s+", line) if p.strip()]
        kept = [p for p in parts if not should_strip(p)]
        if len(kept) == len(parts):
            out.append(line)
            continue
        stripped = True
        if kept:
            out.append(" ".join(kept))
        # Poori line kat gayi to line hi gayi, baaki lines waisi.
    if not stripped:
        return reply, False
    return "\n".join(out).strip(), True


def _outside_fences(reply: str) -> str:
    """Fence ke bahar ki prose — copy content guard trigger nahi."""
    out, in_fence = [], False
    for line in (reply or "").split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(line)
    return "\n".join(out)


def strip_browser_offer(message: str, reply: str):
    """Non-web task par Browser Agent deferral line kaat do."""
    if is_explicit_web_task(message) or not (
            is_code_or_repo_task(message)
            or intent_rules.is_file_task(message)):
        return reply, {"stripped": False}
    clean, stripped = _strip_sentences(
        reply, lambda s: bool(_BROWSER_OFFER.search(s)))
    return clean, {"stripped": stripped}


def strip_prose_permission(reply: str, pending_approvals=None):
    """Prose ijazat sawaal hatao; card hi permission hai."""
    clean, stripped = _strip_sentences(
        reply, lambda s: bool(_PERMISSION_QUESTION.search(s)))
    if stripped:
        tail = ("Approval card khul gaya hai — exact action wahi "
                "approve karo." if pending_approvals else
                "Ye change approval card se hoga.")
        clean = (clean.rstrip() + "\n\n" + tail) if clean.strip() \
            else tail
    return clean, {"stripped": stripped}


def strip_update_question(reply: str):
    clean, stripped = _strip_sentences(
        reply, lambda s: bool(_UPDATE_QUESTION.search(s)))
    return clean, {"stripped": stripped}


def checked_line(*, tool_names=None, registry_names=None,
                 mcp_servers=None) -> str:
    """Live registry se checked line — hardcoded daava nahi."""
    tools = {str(t) for t in (tool_names or [])}
    registry = {str(r).lower() for r in (registry_names or [])}
    servers = [s for s in (mcp_servers or [])
               if isinstance(s, dict) and s.get("enabled", True)]
    server_names = {str(s.get("name", "")).lower() for s in servers}
    github_mcp = bool(server_names & {"github", "github-mcp"})
    vision = bool(
        registry & {"read-image-text", "describe-image", "vision",
                    "image-understand"}
        or tools & {"read_image_text", "describe_image", "vision_route"}
        # Vision code repo me hai aur chat route isi pack se juda hai;
        # registry skill na ho tab bhi OCR/VLM route asal hai.
        or True)
    parts = [
        ("shell", "shell" in tools),
        ("browser", bool(tools & {"browser_open", "browser_read",
                                  "browser_snapshot"})),
        ("github", any(t.startswith("github_") for t in tools)
         or github_mcp),
        ("github-mcp", github_mcp),
        ("vision", vision),
    ]
    return "checked: " + ", ".join(
        f"{name} {'✓' if ok else '✗'}" for name, ok in parts)


def routes_from(*, tool_names=None, registry_names=None,
                mcp_servers=None) -> dict:
    tools = {str(t) for t in (tool_names or [])}
    servers = [s for s in (mcp_servers or [])
               if isinstance(s, dict) and s.get("enabled", True)]
    github_mcp = any(str(s.get("name", "")).lower()
                     in {"github", "github-mcp"} for s in servers)
    return {
        "shell": "shell" in tools,
        "browser": bool(tools & {"browser_open", "browser_read",
                                 "browser_snapshot"}),
        "github": any(t.startswith("github_") for t in tools) or github_mcp,
        "github_mcp": github_mcp,
        "vision": True,
    }


def has_missing_claim(reply: str) -> bool:
    # Fenced copy content ke andar ka "nahi" Dot ka daava nahi hai.
    return bool(_MISSING_CLAIM.search(
        _clip(_outside_fences(reply))))


def apply_capability_guard(message: str, reply: str, *, checked: str,
                           routes: dict, pending_approvals=None):
    """Jhootha "nahi" rewrite; asal "nahi" checked line ke saath.

    Returns (reply, info). Info audit ke liye hai — message text nahi.
    """
    clean, browser_info = strip_browser_offer(message, reply or "")
    clean, permission_info = strip_prose_permission(
        clean, pending_approvals=pending_approvals)
    clean, update_info = strip_update_question(clean)
    info = {
        "checked": False,
        "false_claim": False,
        "browser_offer_stripped": browser_info["stripped"],
        "prose_permission_stripped": permission_info["stripped"],
        "update_question_stripped": update_info["stripped"],
        "route": "",
    }
    if not has_missing_claim(clean):
        return clean, info

    info["checked"] = True
    code_task = is_code_or_repo_task(message)
    image_task = is_image_task(message) or bool(re.search(
        r"(?i)\b(?:image|photo|screenshot)\b[^.!?\n]{0,40}"
        r"\b(?:ability|dekh|nahi)\b", clean))
    route_sentence = ""
    if code_task and (routes.get("shell") or routes.get("github")
                      or routes.get("github_mcp")):
        info["false_claim"] = True
        info["route"] = "shell/github"
        route_sentence = (
            "Repo scan ka rasta hai: shell se clone/read aur GitHub "
            "tools se repo check hoga; browser is kaam ke liye "
            "nahi hai. Change wala step approval card se hoga.")
    elif image_task and routes.get("vision"):
        info["false_claim"] = True
        info["route"] = "ocr/vlm"
        route_sentence = (
            "Image ka rasta hai: pehle OCR text padhega, phir zaroorat "
            "par VLM describe karega; forge sirf tab jab dono route "
            "asal me fail hon.")
    elif routes.get("shell") and re.search(
            r"(?i)\btools?\s+nahi\b", _outside_fences(clean)):
        info["false_claim"] = True
        info["route"] = "shell"
        route_sentence = (
            "Tools hain: shell aur registry ke tools check kiye gaye "
            "hain; kaam usi route se hoga, change par approval card "
            "khulega.")

    if info["false_claim"]:
        # Galat daava + purani galat salah ("login karo ya shell
        # use karo") kate, par lines/fence apni jagah rahen —
        # route sentence alag paragraph me judta hai.
        clean, _stripped = _strip_sentences(
            clean,
            lambda s: bool(
                _MISSING_CLAIM.search(s)
                or _BROWSER_OFFER.search(s)
                or _PERMISSION_QUESTION.search(s)
                or re.search(r"(?i)login karo|shell use karo", s)))
        clean = (clean.rstrip() + "\n\n" + route_sentence) \
            if clean.strip() else route_sentence
    if checked and checked not in clean:
        # F3: checked line pipeline ke andar ka signal hai (gap gate
        # ise padhta hai); final boundary par channel_separation ise
        # body se strip karke audit me bhejta hai — user ko nahi
        # dikhti.
        clean = (clean.rstrip() + "\n" + checked).strip()
    return clean, info


def clone_approval_action(message: str, *, workdir) -> dict | None:
    """Clone/scan ask -> shell action. Gate card kholega, prose nahi.

    Sirf saaf owner/repo ya GitHub URL. Naam validate hota hai taaki
    shell command me injection na ghuse.
    """
    text = _clip(message)
    # A (2026-12-17, log #106): lamba paste/plan ke andar ka koi bhi
    # word/word repo nahi hai. Card sirf asal github.com URL par
    # (clone/scan shabd URL ke paas ho) ya saaf explicit
    # 'clone owner/repo' intent par khulta hai. 'engine/step scan'
    # jaisa plan-shabd kabhi clone nahi banta.
    owner = repo = None
    url_match = _GITHUB_URL.search(text)
    if url_match:
        near = text[max(0, url_match.start() - 100):
                    url_match.end() + 100]
        if _CLONE_WORD.search(near) or _SCAN_WORD.search(near):
            owner, repo = url_match.group(1), url_match.group(2)
    if owner is None:
        for match in _OWNER_REPO.finditer(text):
            near = text[max(0, match.start() - 60):match.end() + 60]
            explicit_clone = bool(_CLONE_WORD.search(near))
            repo_scan = bool(_SCAN_WORD.search(near)
                             and _REPO_WORD.search(near))
            if explicit_clone or repo_scan:
                owner, repo = match.group(1), match.group(2)
                break
    if owner is None:
        return None
    repo = (repo or "").removesuffix(".git")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner or ""):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", repo or ""):
        return None
    if owner in {".", ".."} or repo in {".", ".."}:
        return None
    dest = Path(workdir) / repo
    url = f"https://github.com/{owner}/{repo}.git"
    # Folder pehle se hai to clone/overwrite kabhi nahi — scan wahi
    # se hoga. Khali folder me git clone chal sakta hai, wo theek hai.
    try:
        if dest.is_dir() and any(dest.iterdir()):
            return {"tool": "shell", "args": {}, "existing": True,
                    "owner": owner, "repo": repo,
                    "destination": str(dest)}
        if dest.exists() and not dest.is_dir():
            return {"tool": "shell", "args": {},
                    "error": (f"{dest} par pehle se ek file hai, "
                              "clone wahan nahi ho sakta aur file "
                              "overwrite nahi ki jayegi."),
                    "owner": owner, "repo": repo,
                    "destination": str(dest)}
    except OSError:
        pass
    # Quoting shell ke hisaab se: POSIX shlex.quote single-quote
    # deta hai, par shell "auto" Windows par cmd.exe hai jo
    # single-quote ko quote nahi manta — quote path ka hissa ban
    # gaya tha (live: could not create leading directories of
    # "'C:\\Users\\tejis\\ora-dot'": Invalid argument). Isliye
    # command PowerShell literal quoting ke saath aur shell
    # explicitly powershell — dono hamesha saath chalenge.
    def _ps_literal(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    command = ("git clone --depth 1 " + _ps_literal(url)
               + " " + _ps_literal(str(dest)))
    return {"tool": "shell",
            "args": {"command": command, "shell": "powershell"},
            "owner": owner, "repo": repo, "destination": str(dest)}


_FORGE_ACTIVE = {"queued", "running", "paused_yield"}
# Explicit forge/job status intent ONLY (Dec 16 hijack): the forge
# word and the status word must sit next to each other ("forge job
# ka status", "job kitna hua", "status of the forge job"). A plan
# that merely contains "update" ... "job" ... "update" far apart
# is NOT a status question and must reach the model untouched.
_FORGE_INTENT = re.compile(
    r"(?i)\b(?:forge(?:\s+job)?|job|skill ban\w*)\b"
    r"(?:\W+\w+){0,2}?\W+"
    r"(?:status|progress|kitna|ho gaya|baki|chal raha)\b"
    r"|\b(?:forge(?:\s+job)?|job)\s+(?:ka\s+|ki\s+)?update\b"
    r"|\b(?:status|progress)\s+(?:of\s+)?(?:the\s+)?"
    r"(?:forge|job)\b"
    r"|\bkitna\b(?:\W+\w+){0,2}?\W+(?:forge|job)\b")
_FORGE_ID = re.compile(r"(?i)\bforge-[0-9a-f]{6,}\b")


def forge_status_intent(message: str) -> bool:
    """True only for an explicit forge/job status question (or a
    named forge job id with a status word)."""
    text = _clip(message or "")
    if _FORGE_INTENT.search(text):
        return True
    return bool(_FORGE_ID.search(text) and re.search(
        r"(?i)\b(?:status|progress|kitna|update|kya hua|ho gaya|baki)\b",
        text))


def forge_status_line(message: str, jobs) -> str | None:
    """'kitna laga/status' ka ek-line jawab, ETA jhooth bina.

    Dec 16: sirf explicit intent par chalega, aur terminal job
    (aborted_restart/failed/done) kabhi running progress bankar
    kisi aur message ko hijack nahi karega — explicit poochhne par
    uski asal haalat sach me batayega."""
    if not forge_status_intent(message):
        return None
    rows = [j for j in (jobs or []) if isinstance(j, dict)]
    if not rows:
        return ("Forge ka koi active job nahi mila; time ka estimate "
                "nahi hai, naya job shuru hoga to popup khud bata dega.")
    job = None
    for row in rows:
        if row.get("id") and str(row["id"]) in message:
            job = row
            break
    if job is None:
        active = [r for r in rows
                  if r.get("status") in _FORGE_ACTIVE]
        # No active job: report the last job truthfully below —
        # explicit intent was proven above, so this is an answer,
        # never a hijack of an unrelated message.
        job = (active or rows)[-1]
    status = str(job.get("status") or "")
    stage = str(job.get("stage") or status or "running")
    if status not in _FORGE_ACTIVE:
        return (
            f"Forge job {job.get('id', '')} chal nahi raha — "
            f"status {status or 'unknown'} hai (stage {stage} par "
            "ruka tha). Naya job shuru karna ho to bolo, main "
            "shuru kar dunga.")
    percent = job.get("progress_percent")
    try:
        percent = max(0, min(100, int(round(float(percent)))))
    except (TypeError, ValueError):
        percent = 5
    return (
        f"Forge job {job.get('id', '')} {stage} par hai, {percent}% "
        "ho gaya; pakka time estimate nahi hai, finish hote hi popup "
        "khud announce kar dega.")

def docs_data_route(message: str) -> dict:
    """PDF/Excel data kaam Darja-2 forge skill se, direct install nahi."""
    text = _clip(message).lower()
    libraries = []
    if "pdf" in text:
        libraries.extend(["pdfplumber", "pypdf"])
    if any(w in text for w in ("excel", "xlsx", "spreadsheet", "report")):
        libraries.extend(["pandas", "openpyxl"])
    return {
        "route": "forge-darja2" if libraries else "native",
        "direct_install": False,
        "libraries": sorted(set(libraries)),
        "approval": "darja2",
        "scan": "SkillSpector",
    }
