"""Tests for the recentchanges JSON and YAML feeds."""

import json
from unittest import mock
from urllib.parse import urlencode

import pytest
import web

from infogami.utils.app import find_page, pages
from openlibrary.plugins.upstream.recentchanges import (
    OFFSET_TOO_LARGE_MESSAGE,
    api_recentchanges,
    index,
    index_with_date,
)
from openlibrary.utils.request_context import site as site_context


@pytest.fixture
def site(monkeypatch):
    site = mock.Mock()
    site.recentchanges.return_value = []
    monkeypatch.setattr(web.ctx, "status", "200 OK", raising=False)
    monkeypatch.setattr(web.ctx, "headers", [], raising=False)
    token = site_context.set(site)
    yield site
    site_context.reset(token)


def get_feed(monkeypatch, **params):
    monkeypatch.setattr(web, "input", lambda **defaults: web.storage({**defaults, **params}))
    return index().handle_encoding({}, "json")


@pytest.fixture
def root_feed(monkeypatch):
    """Calls the /recentchanges.json handler with a mocked Infobase request."""

    def call(**params):
        monkeypatch.setattr(web.ctx, "path", "/recentchanges.json", raising=False)
        monkeypatch.setattr(web.ctx, "method", "GET", raising=False)
        monkeypatch.setattr(web.ctx, "status", "200 OK", raising=False)
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)
        monkeypatch.setattr(
            web.ctx,
            "env",
            {"REQUEST_METHOD": "GET", "QUERY_STRING": urlencode(params), "wsgi.input": None},
            raising=False,
        )
        with mock.patch("openlibrary.plugins.upstream.recentchanges.api_code.request", return_value="[]") as request:
            try:
                out = api_recentchanges().GET()
            except web.HTTPError:
                out = None
        query = json.loads(request.call_args[1]["data"]["query"]) if request.called else None
        return out, query, request

    return call


def test_begin_and_end_are_passed_to_the_query(monkeypatch, site):
    get_feed(monkeypatch, begin="2026-08-28T00:00:00", end="2026-08-28T01:00:00")
    query = site.recentchanges.call_args[0][0]
    assert query["begin_date"] == "2026-08-28T00:00:00"
    assert query["end_date"] == "2026-08-28T01:00:00"


@pytest.mark.parametrize(
    ("param", "expected"),
    [
        ("begin", "2026-08-27T18:30:00"),
        ("end", "2026-08-27T18:30:00"),
    ],
)
def test_timezone_offset_is_normalized_to_naive_utc(monkeypatch, site, param, expected):
    get_feed(monkeypatch, **{param: "2026-08-28T00:00:00+05:30"})
    query = site.recentchanges.call_args[0][0]
    query_key = "begin_date" if param == "begin" else "end_date"
    assert query[query_key] == expected


def test_feed_without_begin_and_end_is_unchanged(monkeypatch, site):
    get_feed(monkeypatch)
    query = site.recentchanges.call_args[0][0]
    assert "begin_date" not in query
    assert "end_date" not in query


@pytest.mark.parametrize("param", ["begin", "end"])
@pytest.mark.parametrize("value", ["yesterday", "0001-01-01T00:00:00+05:00"])
def test_invalid_timestamp_is_a_bad_request(monkeypatch, site, param, value):
    get_feed(monkeypatch, **{param: value})
    assert web.ctx.status.startswith("400")
    site.recentchanges.assert_not_called()


def test_offset_over_10000_is_a_bad_request(monkeypatch, site):
    with mock.patch("openlibrary.plugins.upstream.recentchanges.web.badrequest", wraps=web.badrequest) as badrequest:
        get_feed(monkeypatch, offset="10001")

    assert web.ctx.status.startswith("400")
    badrequest.assert_called_once_with(OFFSET_TOO_LARGE_MESSAGE)
    site.recentchanges.assert_not_called()


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"limit": "abc"}, (100, 0)),
        ({"limit": "", "offset": ""}, (100, 0)),
        ({"offset": "abc"}, (100, 0)),
        ({"limit": "-5", "offset": "-1"}, (0, 0)),
        ({"limit": "2000"}, (1000, 0)),
        ({"limit": "0", "offset": "0"}, (0, 0)),
        ({"limit": "1000", "offset": "10000"}, (1000, 10000)),
    ],
)
def test_kind_feed_pagination_is_validated(monkeypatch, site, params, expected):
    get_feed(monkeypatch, **params)
    query = site.recentchanges.call_args[0][0]
    assert (query["limit"], query["offset"]) == expected
    assert isinstance(query["limit"], int)
    assert isinstance(query["offset"], int)


@pytest.mark.parametrize("params", [{"offset": "10001"}, {"offset": "20000"}])
def test_kind_feed_offset_over_10000_is_a_bad_request(monkeypatch, site, params):
    get_feed(monkeypatch, **params)
    assert web.ctx.status.startswith("400")
    site.recentchanges.assert_not_called()


@pytest.mark.parametrize(
    ("call", "expected_key"),
    [
        (lambda: index().GET("/add-book"), "kind"),
        (lambda: index_with_date().GET("2026", None), "begin_date"),
    ],
)
def test_kind_and_date_feeds_default_limit_is_100(monkeypatch, site, call, expected_key):
    monkeypatch.setattr(web.ctx, "encoding", "json", raising=False)
    monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults))
    call()
    query = site.recentchanges.call_args[0][0]
    assert query["limit"] == 100
    assert query["offset"] == 0
    assert expected_key in query


def test_root_default_limit_is_1000(root_feed):
    out, query, request = root_feed()
    assert web.ctx.status.startswith("200")
    assert out.rawtext == "[]"
    assert query == {"limit": 1000, "offset": 0}
    request.assert_called_once_with("/_recentchanges", data={"query": json.dumps(query)})


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"limit": "abc"}, {"limit": 1000, "offset": 0}),
        ({"offset": "abc"}, {"limit": 1000, "offset": 0}),
        ({"limit": "", "offset": ""}, {"limit": 1000, "offset": 0}),
        ({"limit": "-5", "offset": "-1"}, {"limit": 0, "offset": 0}),
        ({"limit": "2000"}, {"limit": 1000, "offset": 0}),
        ({"limit": "0", "offset": "0"}, {"limit": 0, "offset": 0}),
        ({"limit": "1000", "offset": "10000"}, {"limit": 1000, "offset": 10000}),
    ],
)
def test_root_pagination_is_validated(root_feed, params, expected):
    _, query, _ = root_feed(**params)
    assert query == expected
    assert all(isinstance(v, int) for v in query.values())


@pytest.mark.parametrize("offset", ["10001", "20000"])
@pytest.mark.parametrize("as_json_query", [False, True])
def test_root_offset_over_10000_is_a_bad_request(root_feed, offset, as_json_query):
    params = {"query": json.dumps({"offset": offset})} if as_json_query else {"offset": offset}
    with mock.patch("openlibrary.plugins.upstream.recentchanges.web.badrequest", wraps=web.badrequest) as badrequest:
        out, query, request = root_feed(**params)

    assert web.ctx.status.startswith("400")
    assert out is None
    assert query is None
    request.assert_not_called()
    badrequest.assert_called_once_with(OFFSET_TOO_LARGE_MESSAGE)


@pytest.mark.parametrize(
    ("query_json", "expected"),
    [
        ('{"limit": "abc", "offset": "xyz"}', {"limit": 1000, "offset": 0}),
        ('{"limit": "2000", "offset": "-1"}', {"limit": 1000, "offset": 0}),
        ('{"limit": null, "offset": null}', {"limit": 1000, "offset": 0}),
        ('{"limit": "", "offset": ""}', {"limit": 1000, "offset": 0}),
        ('{"limit": 0, "offset": 10000}', {"limit": 0, "offset": 10000}),
        ('{"limit": 25, "offset": 50, "key": "/books/OL1M"}', {"limit": 25, "offset": 50, "key": "/books/OL1M"}),
    ],
)
def test_root_json_query_pagination_is_validated(root_feed, query_json, expected):
    _, query, _ = root_feed(query=query_json)
    assert query == expected
    assert isinstance(query["limit"], int)
    assert isinstance(query["offset"], int)


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"key": "/books/OL1M"}, {"key": "/books/OL1M", "limit": 1000, "offset": 0}),
        ({"type": "/type/edition"}, {"type": "/type/edition", "limit": 1000, "offset": 0}),
        ({"author": "/people/alice"}, {"author": "/people/alice", "limit": 1000, "offset": 0}),
        ({"ip": "127.0.0.1"}, {"ip": "127.0.0.1", "limit": 1000, "offset": 0}),
        ({"bot": "true"}, {"bot": "true", "limit": 1000, "offset": 0}),
    ],
)
def test_root_filters_are_preserved(root_feed, params, expected):
    _, query, _ = root_feed(**params)
    assert query == expected


@pytest.mark.parametrize(
    ("params", "rawtext", "content_type"),
    [
        ({"text": "true"}, "[]", "text/plain"),
        ({"callback": "cb"}, "cb([]);", "application/json"),
        ({"callback": "cb", "text": "true"}, "cb([]);", "text/plain"),
    ],
)
def test_root_jsonp_and_text_response_behavior_are_preserved(root_feed, params, rawtext, content_type):
    out, query, _ = root_feed(**params)
    assert out.rawtext == rawtext
    assert out.content_type == content_type
    assert query == {"limit": 1000, "offset": 0}


class TestRecentchangesRouteOwnership:
    def test_openlibrary_owns_root_json_route(self):
        assert pages["/recentchanges"]["json"] is api_recentchanges

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("/recentchanges.json", api_recentchanges),
            ("/recentchanges/add-book.json", index),
            ("/recentchanges/2026.json", index_with_date),
        ],
    )
    def test_route_owner(self, monkeypatch, path, expected):
        monkeypatch.setattr(web.ctx, "path", path, raising=False)
        monkeypatch.setattr(web.ctx, "encoding", "json", raising=False)
        cls, _ = find_page()
        assert cls is expected
