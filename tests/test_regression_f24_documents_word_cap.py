"""F-24: search_documents built one OR clause per query word with no cap. At
~1000+ words SQLite raised `Expression tree is too large (maximum depth
1000)`, so GET /api/documents?q=... and the search tool crashed on a long
query. The word list is now capped; short queries behave exactly as before."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import documents
from ora_dot.config import Settings
from ora_dot.database import Database


@pytest.fixture()
def env(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    documents.create_document(db, settings, "Northline proposal",
                              "Price is $48,000 for the training.")
    documents.create_document(db, settings, "Bluepeak proposal",
                              "Timeline is six weeks.")
    return db


def test_huge_query_does_not_crash(env):
    q = " ".join(f"word{i}" for i in range(2000))
    assert isinstance(documents.search_documents(env, q), list)


def test_huge_query_still_finds_a_document_named_early(env):
    q = "Northline " + " ".join(f"filler{i}" for i in range(2000))
    titles = [h["title"] for h in documents.search_documents(env, q)]
    assert "Northline proposal" in titles


def test_word_cap_constant_is_sane_and_below_sqlite_limit():
    assert 1 <= documents.MAX_QUERY_WORDS <= 100


def test_unchanged_for_normal_queries(env):
    titles = {h["title"] for h in documents.search_documents(
        env, "Northline Bluepeak")}
    assert titles == {"Northline proposal", "Bluepeak proposal"}
    assert documents.search_documents(env, "") == []
    assert documents.search_documents(env, "   ") == []
    assert documents.search_documents(env, None) == []


def test_duplicates_and_unicode_words(env):
    assert isinstance(documents.search_documents(env, "नमस्ते " * 500), list)
    hits = documents.search_documents(env, "northline " * 3000)
    assert [h["title"] for h in hits] == ["Northline proposal"]


def test_http_route_survives_a_long_query(env, tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = env
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    r = TestClient(app).get(
        "/api/documents", params={"q": " ".join(f"w{i}" for i in range(2000))})
    assert r.status_code != 500
