"""Phase 11 — the router is solid: Hinglish keywords, nothing routed the
wrong way round (file <-> web <-> notes <-> calendar), one-line question
on an ambiguous "wo kholo", list/scan always runs a tool, and a plain
web search starts at the search box, not at a pre-built results URL."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, browser_agent, intent_rules, skills, tools  # noqa: E402
from ora_dot.config import Settings  # noqa: E402
from ora_dot.database import Database  # noqa: E402

REG = skills.load_skills()


def pick(msg):
    return skills.match_skill(msg, REG).name


# ---- the 30-sentence set: (sentence, allowed skills) --------------------
# "Inverted" = a file task on the web skill, a web task on a file/notes
# skill, a note on the calendar. None of these may happen.
CASES = [
    ("list karo files is folder ki", {"general-assistant", "files-organize"}),
    ("scan karo meri downloads folder", {"general-assistant", "files-organize"}),
    (r"C:\Users\me\Documents ki list dikhao", {"general-assistant", "files-organize"}),
    ("scan my folder for large files", {"general-assistant", "files-organize"}),
    ("file ka naam badlo", {"general-assistant", "files-organize"}),
    ("delete karo old logs", {"general-assistant", "files-organize"}),
    ("google pe weather search karo", {"browser-agent"}),
    ("search ddg for best laptop 2026", {"browser-agent"}),
    ("web par latest python version dhundo", {"browser-agent"}),
    ("amazon par jaake price check karo", {"browser-agent"}),
    ("github.com/psf/requests kholo aur padho", {"browser-agent"}),
    ("ye link khol do https://example.com", {"browser-agent"}),
    ("youtube pe lofi music dhundo", {"browser-agent"}),
    ("internet par pakistan ka mausam dekho", {"browser-agent"}),
    ("mera note save karo: kal meeting 5 baje", {"notes-organize", "general-assistant"}),
    ("dhundo mere notes mein budget", {"notes-organize", "general-assistant"}),
    ("kal ka calendar dikhao", {"calendar-assistant", "general-assistant"}),
    ("meeting ka event calendar mein add karo", {"calendar-assistant", "general-assistant"}),
    ("main.py mein bug fix karo", {"code-fix"}),
    ("ye error aa raha hai crash ho raha hai", {"code-fix"}),
    ("python function likho jo prime check kare", {"code-write"}),
    ("pytest chalao aur result batao", {"general-assistant", "code-fix", "code-write"}),
    ("email draft karo boss ko leave ke liye", {"email-assistant", "document-draft"}),
    ("ye document summarize karo report.pdf", {"document-summarize"}),
    ("fix the typo in readme.md", {"code-fix", "general-assistant"}),
    ("hello kaise ho", {"casual-chat", "human-talk"}),
    ("hi", {"casual-chat", "human-talk"}),
    ("kya chal raha hai abhi", {"general-assistant", "casual-chat"}),
    ("open main.py and read it", {"general-assistant", "code-explain", "code-review", "code-fix"}),
    ("C:\\work\\notes.txt padho", {"general-assistant"}),
]


@pytest.mark.parametrize("msg,allowed", CASES)
def test_the_30_sentence_set(msg, allowed):
    assert pick(msg) in allowed, (msg, pick(msg), allowed)


@pytest.mark.parametrize("msg", [
    "C:\\work\\notes.txt padho", "~/Documents ki list karo",
    "/home/me/app.log dekho", "report.pdf kholo",
    "downloads folder scan karo",
])
def test_a_local_file_task_never_goes_to_the_browser(msg):
    assert pick(msg) != "browser-agent", msg


@pytest.mark.parametrize("msg", [
    "google pe search karo chai", "https://example.com kholo",
    "web par dhundo laptop", "ddg search karo news",
])
def test_a_web_task_never_goes_to_files_notes_or_calendar(msg):
    assert pick(msg) not in {"files-organize", "notes-organize",
                             "calendar-assistant", "code-fix",
                             "code-write", "document-summarize"}, msg


def test_a_note_never_goes_to_the_calendar():
    assert pick("mera note save karo: kal meeting 5 baje") != "calendar-assistant"
    assert pick("note likho ki dentist ka appointment hai") != "calendar-assistant"


def test_filenames_are_not_domains():
    assert not intent_rules.has_web_target("main.py kholo")
    assert not intent_rules.has_web_target("report.pdf padho")
    assert intent_rules.has_web_target("example.com kholo")
    assert intent_rules.has_web_target("go to https://x.test/a?b=1")
    assert intent_rules.has_web_target("github.com/psf/requests")


def test_router_is_not_confused_by_huge_or_odd_input():
    assert pick("") in {s.name for s in REG.values()}
    assert pick("x" * 50000)
    assert pick("ख़बर खोजो google पर")      # unicode must not crash


# ---- ambiguity: one line, only when there is truly nothing to go on --------

@pytest.mark.parametrize("msg", ["wo kholo", "isko dekho", "open that",
                                 "ye karo", "usko delete karo", "woh bhejo"])
def test_ambiguous_asks_one_line_question(msg):
    q = intent_rules.ambiguous_question(msg, "")
    assert q and "\n" not in q and len(q) < 160


@pytest.mark.parametrize("msg", [
    "main.py kholo", "https://example.com kholo", "downloads folder kholo",
    "chrome kholo", "hello", "kya haal hai", "list karo", "wo file kholo",
    "open the report.pdf", "isko report.pdf se compare karo",
])
def test_clear_requests_are_not_questioned(msg):
    assert intent_rules.ambiguous_question(msg, "") is None


def test_ambiguity_uses_the_previous_reply_as_context():
    prev = "I found C:\\work\\budget.xlsx and https://x.test/page"
    assert intent_rules.ambiguous_question("wo kholo", prev) is None


def test_ambiguity_answers_in_the_users_language():
    assert "bata" in intent_rules.ambiguous_question("wo kholo", "").lower()
    q = intent_rules.ambiguous_question("open that", "")
    assert "Which" in q


# ---- list / scan must run a tool ------------------------------------------------

def test_required_tool_for_list_and_scan(tmp_path):
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    t, a = intent_rules.required_tool("list karo files is folder ki", s)
    assert t == "list_dir" and Path(a["path"]) == tmp_path
    t, a = intent_rules.required_tool("scan karo meri downloads folder", s)
    assert t == "list_dir" and a["path"].lower().endswith("downloads")
    t, a = intent_rules.required_tool(r"C:\Users\me\Documents ki list dikhao", s)
    assert t == "list_dir" and a["path"] == r"C:\Users\me\Documents"
    t, a = intent_rules.required_tool("show files in ~/Desktop", s)
    assert t == "list_dir" and a["path"].endswith("Desktop")


@pytest.mark.parametrize("msg", [
    "hello", "list of good movies", "scan this website https://x.test",
    "files ke baare mein batao", "kal ka calendar dikhao", "",
])
def test_required_tool_is_not_forced_on_other_requests(msg, tmp_path):
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    assert intent_rules.required_tool(msg, s) is None


class _ProseOnly:
    """A model that answers in prose and never calls a tool."""
    def chat(self, messages, tools=None, model=None, **kw):
        return {"content": "Sure! I have listed everything for you.",
                "tool_calls": []}


def _run(db, settings, message, adapter):
    return asyncio.run(agent.run_chat_async(
        db, settings, adapter, message))


def test_list_karo_runs_list_dir_even_if_the_model_only_talks(tmp_path):
    (tmp_path / "alpha.txt").write_text("a")
    (tmp_path / "beta.md").write_text("b")
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    s.data_dir.mkdir()
    out = _run(db, s, "list karo files is folder ki", _ProseOnly())
    assert any(a["tool"] == "list_dir" for a in out["actions"])
    assert "alpha.txt" in out["reply"] and "beta.md" in out["reply"]


def test_forced_list_respects_the_wall(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    s.data_dir.mkdir()
    (s.data_dir / "secrets.json").write_text("{}")
    out = _run(db, s, f"list karo {s.data_dir / 'secrets.json'}", _ProseOnly())
    assert "secrets.json" not in (out["reply"] or "") or "never" in out["reply"]


def test_ambiguous_message_gets_the_one_line_question_and_no_model_call(
        tmp_path):
    class Boom:
        def chat(self, *a, **k):
            raise AssertionError("the model must not be called")
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    out = _run(db, s, "wo kholo", Boom())
    assert "bata" in out["reply"].lower() and out["actions"] == []


# ---- search starts at the search box, not at a results URL --------------------------

def test_plain_search_no_longer_jumps_to_a_results_url():
    url = browser_agent.derive_start_url("search for best chai in brampton")
    assert url == "https://duckduckgo.com/"
    assert "q=" not in (url or "")


def test_explicit_urls_and_domains_still_open_directly():
    assert browser_agent.derive_start_url(
        "open https://example.com/a") == "https://example.com/a"
    assert browser_agent.derive_start_url(
        "go to example.com").startswith("https://example.com")


def test_browser_agent_prompt_says_type_into_the_search_box():
    import json
    d = json.load(open(Path(skills.__file__).parent / "skills"
                       / "browser-agent.json"))
    p = d["system_prompt"].lower()
    assert "search box" in p and "enter" in p


def test_router_module_wiring():
    assert callable(tools.run_tool)
    src = (Path(skills.__file__).parent / "agent.py").read_text()
    assert "intent_rules.ambiguous_question" in src
    assert "intent_rules.required_tool" in src
