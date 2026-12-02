import json
from unittest.mock import AsyncMock, patch

import web

from openlibrary.core.lists import model as lists_model
from openlibrary.plugins.worksearch.autocomplete import autocomplete, series_autocomplete, works_autocomplete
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
        assert kwargs["limit"] == 14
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


def test_works_autocomplete_fills_limit_despite_orphans():
    ac = works_autocomplete()
    with (
        patch("web.input") as mock_web_input,
        patch("web.header"),
        patch("openlibrary.plugins.worksearch.code.work_search_async", new_callable=AsyncMock) as mock_work_search,
    ):
        mock_web_input.return_value = web.storage(q="foo", limit=3)
        mock_work_search.return_value = {
            "docs": [
                {"key": "/works/OL1M", "title": "Orphan 1"},
                {"key": "/works/OL1W", "title": "Work 1"},
                {"key": "/works/OL2M", "title": "Orphan 2"},
                {"key": "/works/OL2W", "title": "Work 2"},
                {"key": "/works/OL3W", "title": "Work 3"},
                {"key": "/works/OL4W", "title": "Work 4"},
            ]
        }
        result = json.loads(ac.GET().rawtext)
        assert [d["key"] for d in result] == ["/works/OL1W", "/works/OL2W", "/works/OL3W"]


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
