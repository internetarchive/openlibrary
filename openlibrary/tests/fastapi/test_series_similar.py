"""`/series/similar.json`: series that may already be the one someone is creating."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.lists import router
from openlibrary.fastapi.services import series_service
from openlibrary.fastapi.services.series_service import name_query, name_tokens


@pytest.mark.parametrize(
    ("name", "tokens"),
    [
        ("The Harry Potter Series", ["harry", "potter"]),
        ("Harry Potter (series)", ["harry", "potter"]),
        ("A Song of Ice and Fire", ["song", "of", "ice", "and", "fire"]),
        ("The Lord of the Rings", ["lord", "of", "the", "rings"]),
        ("Percy Jackson & the Olympians", ["percy", "jackson", "the", "olympians"]),
        ("Ender's Game saga", ["ender's", "game"]),
        ("Les Rougon-Macquart", ["les", "rougon", "macquart"]),
        ("The Series", []),
        ("", []),
    ],
)
def test_name_tokens(name, tokens):
    assert name_tokens(name) == tokens


def test_name_query_allows_typos_and_an_unfinished_last_word():
    assert name_query(["hary", "pot"]) == "name:(hary~1 (pot* OR pot))"
    assert name_query(["chronicles", "of", "narnia"]) == "name:(chronicles~2 of (narnia* OR narnia~1))"
    assert name_query(["1984"]) == "name:((1984* OR 1984))"


HARRY_POTTER_WORKS = [
    {"key": "/works/OL2W", "title": "Chamber of Secrets", "author_name": ["J. K. Rowling"], "series_key": ["OL1L"], "series_position": ["2"]},
    {"key": "/works/OL9W", "title": "The Complete Collection", "author_name": ["J. K. Rowling"], "series_key": ["OL1L"], "series_position": ["1-7"]},
    {
        "key": "/works/OL1W",
        "title": "Philosopher's Stone",
        "author_name": ["J. K. Rowling"],
        "cover_i": 42,
        "series_key": ["OL5L", "OL1L"],
        "series_position": ["", "1"],
    },
]


class FakeSolr:
    """Answers each kind of query the service makes from canned docs, and records the queries."""

    def __init__(self, named=(), titled=(), holding=(), works=HARRY_POTTER_WORKS):
        self.named, self.titled, self.holding, self.works = named, titled, holding, works
        self.queries: list[str] = []

    async def select_async(self, query, **kwargs):
        self.queries.append(query)
        if query.startswith("name:"):
            docs = self.named
        elif query.startswith("title:"):
            docs = self.titled
        elif query.startswith("key:"):
            docs = self.holding
        else:
            docs = self.works
        return SimpleNamespace(docs=list(docs))


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture
def solr(monkeypatch):
    def install(**docs) -> FakeSolr:
        fake = FakeSolr(**docs)
        monkeypatch.setattr(series_service, "get_solr", lambda: fake)
        return fake

    return install


def test_similar_is_not_taken_for_a_series_id(client, solr):
    solr()
    resp = client.get("/series/similar.json")
    assert resp.status_code == 200
    assert resp.json() == {"by_name": [], "by_works": []}


def test_by_name_summarises_each_series_in_series_order(client, solr):
    solr(named=[{"key": "/series/OL1L", "name": "Harry Potter"}])
    [match] = client.get("/series/similar.json", params={"name": "the hary poter series"}).json()["by_name"]
    assert match["key"] == "/series/OL1L"
    assert match["name"] == "Harry Potter"
    assert match["work_count"] == 3
    assert match["authors"] == ["J. K. Rowling"]
    assert [(work["position"], work["cover_id"]) for work in match["works"]] == [("1", 42), ("2", None), ("1-7", None)]
    assert match["matched_title"] is None


def test_by_name_adds_series_holding_a_book_with_that_title(client, solr):
    fake = solr(
        named=[],
        titled=[{"title": "A Game of Thrones", "series_key": ["OL1L"], "series_name": ["A Song of Ice and Fire"]}],
    )
    [match] = client.get("/series/similar.json", params={"name": "Game of Thrones"}).json()["by_name"]
    assert match["name"] == "A Song of Ice and Fire"
    assert match["matched_title"] == "A Game of Thrones"
    assert 'title:"game of thrones" OR alternative_title:"game of thrones"' in fake.queries


def test_by_name_does_not_search_titles_for_one_word(client, solr):
    fake = solr(named=[])
    assert client.get("/series/similar.json", params={"name": "Dune"}).json()["by_name"] == []
    assert not any(query.startswith("title:") for query in fake.queries)


def test_by_name_puts_empty_series_last_and_leaves_out_the_one_being_edited(client, solr):
    solr(
        named=[
            {"key": "/series/OL7L", "name": "Harry Potter"},
            {"key": "/series/OL5L", "name": "Harry Potter"},
            {"key": "/series/OL1L", "name": "Harry Potter"},
        ]
    )
    matches = client.get("/series/similar.json", params={"name": "Harry Potter", "exclude": "OL5L"}).json()["by_name"]
    assert [(match["key"], match["work_count"]) for match in matches] == [("/series/OL1L", 3), ("/series/OL7L", 0)]


def test_too_short_a_name_is_not_looked_up(client, solr):
    fake = solr()
    assert client.get("/series/similar.json", params={"name": "The Ha"}).json()["by_name"] == []
    assert fake.queries == []


def test_by_works_lists_the_series_and_which_of_the_works_are_in_it(client, solr):
    solr(
        holding=[
            {"key": "/works/OL1W", "series_key": ["OL5L", "OL1L"], "series_name": ["Wizarding World", "Harry Potter"]},
            {"key": "/works/OL2W", "series_key": ["OL1L"], "series_name": ["Harry Potter"]},
            {"key": "/works/OL3W"},
        ]
    )
    matches = client.get("/series/similar.json", params={"works": "OL1W,OL2W,OL3W"}).json()["by_works"]
    assert [match["name"] for match in matches] == ["Harry Potter", "Wizarding World"]
    assert [(work["key"], work["position"]) for work in matches[0]["shared"]] == [("/works/OL1W", "1"), ("/works/OL2W", "2")]
    assert [work["key"] for work in matches[1]["shared"]] == ["/works/OL1W"]


def test_by_works_leaves_out_the_series_being_edited(client, solr):
    solr(holding=[{"key": "/works/OL2W", "series_key": ["OL1L"], "series_name": ["Harry Potter"]}])
    assert client.get("/series/similar.json", params={"works": "OL2W", "exclude": "OL1L"}).json()["by_works"] == []


@pytest.mark.parametrize("params", [{"works": "OL1M"}, {"works": "OL1W;OL2W"}, {"exclude": "/series/OL1L"}, {"name": "x" * 201}])
def test_rejects_malformed_params(client, solr, params):
    solr()
    assert client.get("/series/similar.json", params=params).status_code == 422
