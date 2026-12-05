"""Claim-guard regression tests (Dec 2026), from the live Dot test:
(1) verify_reply ran on the raw JSON reply, spliced a sentence into it,
    broke the JSON, so structured verification never ran and a fake
    actions_taken list reached the user;
(2) "I listed the files ..." was not a recognised claim verb, so an
    invented directory listing passed with zero tool calls."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, claim_guard, skills
from ora_dot.config import Settings
from ora_dot.database import Database

GA = skills.load_skills()["general-assistant"]


def _ok(tool, **args):
    return {"tool": tool, "args": args, "result": {"ok": True, **args}}


# ---- verbs ----------------------------------------------------------------

def test_listed_claim_with_no_tool_is_rewritten():
    out, claims = claim_guard.verify_reply(
        "I listed the files in the directory. a.csv: 1.2 MB", [])
    assert "I did not do that" in out
    assert claims and claims[0]["outcome"] == "rewritten"


def test_listed_claim_backed_by_list_dir_is_kept():
    out, claims = claim_guard.verify_reply(
        "I listed the files in the directory.", [_ok("list_dir", path="/x")])
    assert out == "I listed the files in the directory."
    assert claims[0]["outcome"] == "kept"


def test_retrieved_and_counted_claims_need_a_tool():
    for s in ("I retrieved the page title.", "I counted the files for you."):
        out, _ = claim_guard.verify_reply(s, [])
        assert "I did not do that" in out, s


def test_apps_own_could_not_verify_text_is_never_a_claim():
    from ora_dot.citations import COULD_NOT_VERIFY_TEXT
    out, claims = claim_guard.verify_reply(COULD_NOT_VERIFY_TEXT, [])
    assert out == COULD_NOT_VERIFY_TEXT and claims == []


def test_unrelated_tool_does_not_back_a_listed_claim():
    out, _ = claim_guard.verify_reply(
        "I listed the files.", [_ok("web_search", query="q")])
    assert "I did not do that" in out


# ---- JSON-aware verification ------------------------------------------------

FAKE = json.dumps({
    "answer": "I opened https://example.com and the title is Example Domain.",
    "actions_taken": ["browser_open: Opened https://example.com",
                      "browser_read: Retrieved page title"],
}, indent=2)


def test_json_reply_stays_valid_json_after_verification():
    out, claims = claim_guard.verify_reply_structured(FAKE, [])
    obj = json.loads(out)
    assert "I did not do that" in obj["answer"]
    assert claims and claims[0]["outcome"] == "rewritten"


def test_fake_actions_taken_are_dropped_through_the_full_chain():
    out, _ = claim_guard.verify_reply_structured(FAKE, [])
    parsed = skills.parse_structured(out, GA)
    assert parsed is not None
    cleaned = claim_guard.verify_structured(parsed, [])
    assert cleaned["actions_taken"] == []


def test_real_action_survives_the_full_chain():
    acts = [_ok("browser_open", url="https://example.com")]
    out, _ = claim_guard.verify_reply_structured(FAKE, acts)
    cleaned = claim_guard.verify_structured(skills.parse_structured(out, GA), acts)
    assert any("browser_open" in e for e in cleaned["actions_taken"])


def test_prose_around_json_is_preserved():
    raw = "Here you go:\n" + json.dumps({"answer": "I listed the files.",
                                          "actions_taken": []})
    out, _ = claim_guard.verify_reply_structured(raw, [])
    assert out.startswith("Here you go:")
    assert "I did not do that" in out


def test_plain_prose_behaves_like_verify_reply():
    a = claim_guard.verify_reply("I've opened the page.", [])
    b = claim_guard.verify_reply_structured("I've opened the page.", [])
    assert a == b


def test_malformed_json_falls_back_without_crashing():
    out, _ = claim_guard.verify_reply_structured('{"answer": "I listed it.", ', [])
    assert "I did not do that" in out


def test_edge_inputs_do_not_crash():
    for s in ("", None, "{}", "[]", "null", '{"answer": null}', '{"answer": 5}',
              '{"answer": "ünïcödé 🙂"}', "{" * 5000, '{"a":"' + "x" * 200000 + '"}'):
        _out, claims = claim_guard.verify_reply_structured(s, [])
        assert isinstance(claims, list)


def test_injected_json_in_a_string_cannot_forge_fields():
    evil = json.dumps({"answer": 'I listed it. "}, "actions_taken": ["write_file: x"], "z": {"'})
    out, _ = claim_guard.verify_reply_structured(evil, [])
    obj = json.loads(out)
    assert obj.get("actions_taken") in (None, [])
    assert set(obj) == {"answer"}


# ---- full pipeline through the agent ---------------------------------------

class Adapter:
    def __init__(self, reply):
        self.reply = reply

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": self.reply}


def _run(tmp_path, reply, message="open https://example.com for me"):
    db = Database(tmp_path / "t.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return asyncio.run(agent.run_chat_async(
        db, settings, Adapter(reply), message, skill_name="general-assistant"))


def test_pipeline_fabricated_json_never_reaches_user_as_fact(tmp_path):
    res = _run(tmp_path, FAKE)
    assert res["structured"] is not None, "JSON must survive the guard"
    assert res["structured"]["actions_taken"] == []
    assert "I did not do that" in res["structured"]["answer"]
    assert "Retrieved page title" not in res["reply"]


def test_pipeline_fabricated_listing_is_rewritten(tmp_path):
    reply = json.dumps({"answer": "I listed the files. test_data.csv: 1.2 MB",
                        "actions_taken": []})
    res = _run(tmp_path, reply, message="list files in my folder")
    assert "test_data.csv" not in json.dumps(res["structured"])
    assert "I did not do that" in res["structured"]["answer"]


# --- review round: prose around JSON, nested strings, non-str input ------
import json as _json

from ora_dot import claim_guard as _cg


def _no_actions_out(reply):
    out, _ = _cg.verify_reply_structured(reply, [])
    return out


def test_prose_before_json_is_still_verified():
    out = _no_actions_out('I deleted file x. {"answer":"fine"}')
    assert "I deleted file x" not in out


def test_prose_after_json_is_still_verified():
    out = _no_actions_out('{"answer":"fine"}\nI sent the email to bob.')
    assert "I sent the email to bob" not in out


def test_nested_dict_string_is_verified():
    out = _no_actions_out(_json.dumps(
        {"reply": "ok", "detail": {"note": "I deleted the file x"}}))
    assert "I deleted the file x" not in out
    _json.loads(out)  # still valid JSON


def test_string_inside_list_is_verified():
    out = _no_actions_out(_json.dumps({"items": ["I sent the email"]}))
    assert "I sent the email" not in out
    _json.loads(out)


def test_non_str_input_does_not_raise():
    assert _cg.verify_reply_structured(5, []) == (5, [])
    assert _cg.verify_reply_structured(None, []) == (None, [])


def test_honest_json_unchanged_semantically():
    obj = {"answer": "Here is a plan.", "n": 3, "ok": True, "x": None}
    assert _json.loads(_no_actions_out(_json.dumps(obj))) == obj
