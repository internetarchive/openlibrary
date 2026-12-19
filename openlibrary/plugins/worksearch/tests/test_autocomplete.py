import json
from unittest.mock import AsyncMock, patch

import pytest
import web

from openlibrary.core.lists import model as lists_model
from openlibrary.plugins.worksearch.autocomplete import (
    add_prefix_to_last_word,
    authors_autocomplete,
    autocomplete,
    series_autocomplete,
    works_autocomplete,
)
from openlibrary.plugins.worksearch.code import SearchResponse
from openlibrary.plugins.worksearch.schemes.authors import AuthorSearchScheme
from openlibrary.utils.solr import Solr


def test_autocomplete():
    ac = autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
        patch("openlibrary.plugins.worksearch.autocomplete.get_solr") as mock_get_solr,
    ):
        mock_get_solr.return_value = Solr("http://foohost:8983/solr")
        mock_web_input.return_value = web.storage(q="foo", limit=5)
        mock_solr_select.return_value = {"docs": []}
        ac.GET()
        # assert solr_select called with correct params
        assert mock_solr_select.call_args[0][0] == 'title:"foo"^2 OR title:(foo*) OR name:"foo"^2 OR name:(foo*)'
        # check kwargs
        assert mock_solr_select.call_args.kwargs["fq"] == ("-type:edition",)
        assert mock_solr_select.call_args.kwargs["q_op"] == "AND"
        assert mock_solr_select.call_args.kwargs["rows"] == 5


def test_works_autocomplete():
    ac = works_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.work_search_async", new_callable=AsyncMock) as mock_work_search,
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
    ):
        mock_web_input.return_value = web.storage(q='harry "potter', limit=7)
        mock_work_search.return_value = {
            "docs": [
                {"key": "/works/OL123W", "title": "Foo Bar", "subtitle": "Baz"},
                {"key": "/works/OL456W", "title": "Foo Baz"},
                {"key": "/works/OL789M", "title": "Orphaned edition"},
            ]
        }
        result = json.loads(ac.GET().rawtext)

        mock_solr_select.assert_not_called()
        # The raw query goes through the default work search, unescaped
        assert mock_work_search.call_args.args[0] == {"q": 'harry "potter'}
        kwargs = mock_work_search.call_args.kwargs
        assert kwargs["limit"] == 7
        assert kwargs["fields"] == works_autocomplete.fl
        assert kwargs["facet"] is False
        assert kwargs["spellcheck_count"] == 0
        assert result == [
            {
                "key": "/works/OL123W",
                "title": "Foo Bar",
                "subtitle": "Baz",
                "full_title": "Foo Bar: Baz",
                "name": "Foo Bar",
            },
            {
                "key": "/works/OL456W",
                "title": "Foo Baz",
                "full_title": "Foo Baz",
                "name": "Foo Baz",
            },
        ]


def test_works_autocomplete_olid():
    ac = works_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.work_search_async", new_callable=AsyncMock) as mock_work_search,
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
        patch("openlibrary.plugins.worksearch.autocomplete.get_solr") as mock_get_solr,
    ):
        mock_get_solr.return_value = Solr("http://foohost:8983/solr")
        for q in ("OL123W", "https://openlibrary.org/works/OL123W/Foo_Bar"):
            mock_web_input.return_value = web.storage(q=q, limit=5)
            mock_solr_select.return_value = {"docs": [{"key": "/works/OL123W", "type": "work", "title": "Foo Bar"}]}
            result = json.loads(ac.GET().rawtext)
            assert mock_solr_select.call_args[0][0] == 'key:"/works/OL123W"'
            assert mock_solr_select.call_args.kwargs["fq"] == ("type:work",)
            assert [d["key"] for d in result] == ["/works/OL123W"]
        mock_work_search.assert_not_called()

        # OLID missing from solr falls back to the db
        mock_web_input.return_value = web.storage(q="OL123W", limit=5)
        mock_solr_select.return_value = {"docs": []}
        with patch.object(ac, "db_fetch", return_value={"key": "/works/OL123W", "title": "Foo Bar"}) as db_fetch:
            result = json.loads(ac.GET().rawtext)
            db_fetch.assert_called_once_with("/works/OL123W")
            assert [d["key"] for d in result] == ["/works/OL123W"]


def test_works_autocomplete_blank_query():
    ac = works_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.work_search_async", new_callable=AsyncMock) as mock_work_search,
    ):
        mock_web_input.return_value = web.storage(q="   ", limit=5)
        assert json.loads(ac.GET().rawtext) == []
        mock_work_search.assert_not_called()


def test_series_autocomplete_olid():
    ac = series_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
        patch("openlibrary.plugins.worksearch.autocomplete.get_solr") as mock_get_solr,
        patch.object(ac, "db_fetch", return_value=None),
    ):
        mock_get_solr.return_value = Solr("http://foohost:8983/solr")
        mock_web_input.return_value = web.storage(q="OL327669L", limit=5)
        mock_solr_select.return_value = {"docs": []}
        ac.GET()
        assert mock_solr_select.call_args[0][0] == 'key:"/series/OL327669L"'


def test_series_autocomplete_url():
    ac = series_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
        patch("openlibrary.plugins.worksearch.autocomplete.get_solr") as mock_get_solr,
        patch.object(ac, "db_fetch", return_value=None),
    ):
        mock_get_solr.return_value = Solr("http://foohost:8983/solr")
        mock_web_input.return_value = web.storage(q="https://openlibrary.org/series/OL327669L/Bright_Falls", limit=5)
        mock_solr_select.return_value = {"docs": []}
        ac.GET()
        assert mock_solr_select.call_args[0][0] == 'key:"/series/OL327669L"'


def test_series_autocomplete_db_fallback(mock_site):
    lists_model.register_models()
    mock_site.save({"key": "/series/OL5L", "type": {"key": "/type/series"}, "name": "Unindexed Series"})
    ac = series_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
        patch("openlibrary.plugins.worksearch.autocomplete.get_solr") as mock_get_solr,
    ):
        mock_get_solr.return_value = Solr("http://foohost:8983/solr")
        mock_web_input.return_value = web.storage(q="OL5L", limit=5)
        mock_solr_select.return_value = {"docs": []}
        result = json.loads(ac.GET().rawtext)
    assert result == [{"key": "/series/OL5L", "name": "Unindexed Series"}]


def _author_search_response(docs: list[dict]) -> SearchResponse:
    return SearchResponse(facet_counts=None, sort="", docs=docs, num_found=len(docs), solr_select="")


def test_authors_autocomplete():
    ac = authors_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as mock_run_solr_query,
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
    ):
        mock_web_input.return_value = web.storage(q="  stephen ki ", limit="7")
        mock_run_solr_query.return_value = _author_search_response(
            [
                {
                    "key": "/authors/OL19981A",
                    "name": "Stephen King",
                    "alternate_names": ["Stephen king", "King, Stephen (1947- )"],
                    "birth_date": "21 September 1947",
                    "work_count": 669,
                    "top_work": "Carrie",
                    "top_subjects": ["Fiction, horror"],
                },
                {"key": "/authors/OL529440A", "name": "Anthony Stephen King", "birth_date": "1934", "work_count": 10},
            ]
        )
        result = json.loads(ac.GET().rawtext)

        mock_solr_select.assert_not_called()
        scheme, param = mock_run_solr_query.call_args.args
        assert isinstance(scheme, AuthorSearchScheme)
        assert param == {"q": "stephen ki*"}
        kwargs = mock_run_solr_query.call_args.kwargs
        assert kwargs["rows"] == 7
        assert kwargs["fields"] == authors_autocomplete.fl
        assert kwargs["facet"] is False
        assert kwargs["extra_params"] == [("boost", "log(sum(work_count,2))")]
        assert kwargs["request_label"] == "AUTHOR_AUTOCOMPLETE"
        # Solr's ranking is kept as is
        assert result == [
            {
                "key": "/authors/OL19981A",
                "name": "Stephen King",
                "alternate_names": ["Stephen king", "King, Stephen (1947- )"],
                "birth_date": "21 September 1947",
                "work_count": 669,
                "works": ["Carrie"],
                "subjects": ["Fiction, horror"],
            },
            {"key": "/authors/OL529440A", "name": "Anthony Stephen King", "birth_date": "1934", "work_count": 10, "works": [], "subjects": []},
        ]


@pytest.mark.parametrize(
    ("limit", "rows"),
    [(5, 5), ("11", 11), ("1000", 50), ("0", 1), ("-3", 1), ("abc", 5)],
)
def test_authors_autocomplete_limit(limit, rows):
    ac = authors_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as mock_run_solr_query,
    ):
        mock_web_input.return_value = web.storage(q="dickens", limit=limit)
        mock_run_solr_query.return_value = _author_search_response([])
        assert json.loads(ac.GET().rawtext) == []
        assert mock_run_solr_query.call_args.kwargs["rows"] == rows


def test_authors_autocomplete_solr_error():
    ac = authors_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as mock_run_solr_query,
    ):
        mock_web_input.return_value = web.storage(q="dickens", limit=5)
        mock_run_solr_query.return_value = SearchResponse(facet_counts=None, sort=None, docs=[], num_found=None, solr_select="", error="boom")
        assert json.loads(ac.GET().rawtext) == []


def test_authors_autocomplete_olid():
    ac = authors_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as mock_run_solr_query,
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
        patch("openlibrary.plugins.worksearch.autocomplete.get_solr") as mock_get_solr,
    ):
        mock_get_solr.return_value = Solr("http://foohost:8983/solr")
        for q in ("OL2162284A", "https://openlibrary.org/authors/OL2162284A/Stephen_King"):
            mock_web_input.return_value = web.storage(q=q, limit=5)
            mock_solr_select.return_value = {"docs": [{"key": "/authors/OL2162284A", "name": "Stephen King"}]}
            result = json.loads(ac.GET().rawtext)
            assert mock_solr_select.call_args[0][0] == 'key:"/authors/OL2162284A"'
            assert mock_solr_select.call_args.kwargs["fq"] == ("type:author",)
            assert result == [{"key": "/authors/OL2162284A", "name": "Stephen King", "works": [], "subjects": []}]
        mock_run_solr_query.assert_not_called()

        # OLID missing from solr falls back to the db
        mock_web_input.return_value = web.storage(q="OL2162284A", limit=5)
        mock_solr_select.return_value = {"docs": []}
        with patch.object(ac, "db_fetch", return_value={"key": "/authors/OL2162284A", "name": "Stephen King"}) as db_fetch:
            result = json.loads(ac.GET().rawtext)
            db_fetch.assert_called_once_with("/authors/OL2162284A")
            assert [d["key"] for d in result] == ["/authors/OL2162284A"]


class _FakeThing(web.storage):
    def get_authors(self):
        return self["authors"]

    def as_fake_solr_record(self):
        return {"key": self.key, "name": self.name, "work_count": 0}


@pytest.mark.parametrize(
    "q",
    [
        "OL82548W",
        "https://openlibrary.org/works/OL82548W/Harry_Potter",
        "OL27306068M",
        "https://openlibrary.org/books/OL27306068M/x/edit",
        # Merged into OL82548W
        "OL1W",
        # Merged into OL1W, which was then merged into OL82548W
        "OL2W",
    ],
)
def test_authors_autocomplete_work_or_edition_olid(q):
    rowling = _FakeThing(key="/authors/OL23919A", name="J. K. Rowling")
    unindexed = _FakeThing(key="/authors/OL1A", name="Unindexed Author")
    things = {
        "/works/OL82548W": _FakeThing(type=web.storage(key="/type/work"), authors=[rowling, unindexed]),
        # An edition's authors include its work's, so the same author can appear twice
        "/books/OL27306068M": _FakeThing(type=web.storage(key="/type/edition"), authors=[rowling, unindexed, rowling]),
        "/works/OL1W": _FakeThing(type=web.storage(key="/type/redirect"), location="/works/OL82548W"),
        "/works/OL2W": _FakeThing(type=web.storage(key="/type/redirect"), location="/works/OL1W"),
    }
    ac = authors_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.autocomplete.site") as mock_site,
        patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as mock_run_solr_query,
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
        patch("openlibrary.plugins.worksearch.autocomplete.get_solr") as mock_get_solr,
    ):
        mock_get_solr.return_value = Solr("http://foohost:8983/solr")
        mock_site.get.return_value.get.side_effect = things.get
        mock_web_input.return_value = web.storage(q=q, limit=11)
        mock_solr_select.return_value = {"docs": [{"key": "/authors/OL23919A", "name": "J. K. Rowling", "work_count": 9, "top_work": "Harry Potter"}]}
        result = json.loads(ac.GET().rawtext)

    mock_run_solr_query.assert_not_called()
    assert mock_solr_select.call_args[0][0] == 'key:("/authors/OL23919A" OR "/authors/OL1A")'
    assert mock_solr_select.call_args.kwargs["fq"] == ("type:author",)
    assert result == [
        {"key": "/authors/OL23919A", "name": "J. K. Rowling", "work_count": 9, "works": ["Harry Potter"], "subjects": []},
        {"key": "/authors/OL1A", "name": "Unindexed Author", "work_count": 0, "works": [], "subjects": []},
    ]


@pytest.mark.parametrize(
    "thing",
    [
        None,
        _FakeThing(type=web.storage(key="/type/work"), authors=[]),
        _FakeThing(type=web.storage(key="/type/delete")),
        # Every lookup returns this redirect again, i.e. a redirect cycle
        _FakeThing(type=web.storage(key="/type/redirect"), location="/works/OL82548W"),
    ],
)
def test_authors_autocomplete_work_olid_without_authors(thing):
    ac = authors_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.autocomplete.site") as mock_site,
        patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as mock_run_solr_query,
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
    ):
        mock_site.get.return_value.get.return_value = thing
        mock_web_input.return_value = web.storage(q="OL82548W", limit=5)
        assert json.loads(ac.GET().rawtext) == []
    mock_run_solr_query.assert_not_called()
    mock_solr_select.assert_not_called()


def test_authors_autocomplete_blank_query():
    ac = authors_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as mock_run_solr_query,
        patch("openlibrary.utils.solr.Solr.select") as mock_solr_select,
    ):
        for q in ("", "   "):
            mock_web_input.return_value = web.storage(q=q, limit=5)
            assert json.loads(ac.GET().rawtext) == []
        mock_run_solr_query.assert_not_called()
        mock_solr_select.assert_not_called()


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("stephen ki", "stephen ki*"),
        ("agatha chris", "agatha chris*"),
        ("King, Stephen", "King, Stephen*"),
        ("dickens", "dickens*"),
        ("brontë", "brontë*"),
        # Han and Hiragana are indexed a character per token, so a prefix would match nothing
        ("村上春樹", "村上春樹"),
        ("莫言", "莫言"),
        ("Haruki 村上", "Haruki 村上"),
        # A single letter is expanded only after another word
        ("stephen k", "stephen k*"),
        ("Dickens, C", "Dickens, C*"),
        ("k", "k"),
        (" k", " k"),
        # Left alone: query syntax, or punctuation the prefix wouldn't survive
        ("name:king", "name:king"),
        ('"stephen king"', '"stephen king"'),
        ("king*", "king*"),
        ("jean-paul", "jean-paul"),
        ("o'brien", "o'brien"),
        ("(foo", "(foo"),
        ("foo AND bar", "foo AND bar*"),
    ],
)
def test_add_prefix_to_last_word(q, expected):
    assert add_prefix_to_last_word(q) == expected


@pytest.mark.parametrize("q", ["stephen ki", "King, Stephen", "name:king", "foo AND bar", '"stephen', "king*", "brontë", "a:b:c", "(foo", "foo OR"])
def test_author_autocomplete_queries_parse(q):
    """Whatever the user types, the author scheme turns it into a query rather than raising."""
    assert AuthorSearchScheme(lang="en").process_user_query(add_prefix_to_last_word(q))
