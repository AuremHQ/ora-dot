"""G3: memory compaction must not lose detail.

Compaction happens more than once in a long chat. The second pass
used to overwrite the first summary without ever reading it, and
exact details (PR numbers, paths, amounts, dates, URLs) survived
only if the small model happened to copy them.
"""
import asyncio

from ora_dot import context


class FakeAdapter:
    def __init__(self, reply):
        self.reply = reply
        self.seen = ""

    async def achat(self, messages):
        self.seen = "\n".join(m["content"] for m in messages)
        if isinstance(self.reply, Exception):
            raise self.reply
        return {"content": self.reply}


DROPPED = [
    {"role": "user", "content": "PR #271 merge karna hai, file "
     "backend/ora_dot/context.py me hai"},
    {"role": "assistant", "content": "Budget $1,860.00 hai, date "
     "2026-12-17, link https://github.com/AuremHQ/ora-dot/pull/271"},
]


def test_exact_details_survive_even_if_model_drops_them():
    adapter = FakeAdapter("User ne merge ki baat ki.")
    out = asyncio.run(context.summarise_dropped(adapter, DROPPED))
    assert out is not None
    for exact in ("#271", "backend/ora_dot/context.py", "$1,860.00",
                  "2026-12-17",
                  "https://github.com/AuremHQ/ora-dot/pull/271"):
        assert exact in out, exact


def test_second_compaction_keeps_first_summary():
    adapter = FakeAdapter("Nayi baat: flicker fix ho gaya.")
    existing = "Purani baat: Sentinel draft proof baki hai, PR #271."
    out = asyncio.run(context.summarise_dropped(
        adapter, DROPPED, existing_summary=existing))
    assert existing in adapter.seen  # model ko purani summary mili
    assert "Sentinel draft proof baki" in out
    assert "flicker fix" in out


def test_model_failure_keeps_existing_and_exact_details():
    adapter = FakeAdapter(RuntimeError("ollama down"))
    existing = "Purani summary line."
    out = asyncio.run(context.summarise_dropped(
        adapter, DROPPED, existing_summary=existing))
    assert out is not None
    assert "Purani summary line." in out
    assert "#271" in out


def test_newest_dropped_turns_reach_the_model():
    filler = [{"role": "user", "content": "purani baat " * 200}
              for _ in range(10)]
    newest = {"role": "user",
              "content": "SABSE NAYI BAAT: kal 15:44 par merge karna"}
    adapter = FakeAdapter("summary")
    asyncio.run(context.summarise_dropped(adapter, filler + [newest]))
    assert "SABSE NAYI BAAT" in adapter.seen


def test_secret_like_strings_never_enter_summary():
    dropped = [{"role": "user", "content":
                "token ghp_1234567890abcdefghijklmnopqrstuv hai, "
                "PR #276 baki hai"}]
    adapter = FakeAdapter("summary")
    out = asyncio.run(context.summarise_dropped(adapter, dropped))
    assert "ghp_" not in (out or "")
    assert "#276" in (out or "")


def test_refresh_merges_instead_of_overwriting():
    class FakeDB:
        def __init__(self):
            self.summary = "Pehli summary: G2 proof baki."
            self.saved = None

        def query_one(self, sql, params):
            return {"summary": self.summary}

        def execute(self, sql, params):
            self.saved = params[0]

    db = FakeDB()
    adapter = FakeAdapter("Dusri summary: G3 shuru.")
    asyncio.run(context.refresh_summary_if_needed(
        db, None, adapter, "conv1", DROPPED))
    assert db.saved is not None
    assert "G2 proof baki" in db.saved
    assert "G3 shuru" in db.saved
    assert "#271" in db.saved
