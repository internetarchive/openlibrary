"""Tests for Solr-backed edition key lookup and Work.get_sorted_editions hydration."""

from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

import pytest
import web

from infogami.utils import delegate, macro
from openlibrary.core import db, lending
from openlibrary.plugins.upstream import code as upstream_code
from openlibrary.plugins.upstream import utils as upstream_utils
from openlibrary.plugins.worksearch.code import (
    SolrWorkEditionsResult,
    _normalize_edition_table_query,
    get_solr_edition_access_for_work,
    get_solr_scan_access,
    query_solr_editions_for_work,
)
from openlibrary.plugins.worksearch.schemes.editions import EditionSearchScheme
from openlibrary.utils.request_context import site as req_site


class TestGetSolrEditionAccessForWork:
    """Unit tests for get_solr_edition_access_for_work."""

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_query_params_and_key_extraction(self, mock_run_solr):
        mock_run_solr.return_value = MagicMock(
            docs=[{"key": "/books/OL1M", "ebook_access": "public"}, {"key": "/books/OL2M"}, {"title": "No key"}],
            num_found=2,
            error=None,
        )

        keys = get_solr_edition_access_for_work("/works/OL82536W", ebooks_only=False, limit=10)

        assert keys == {"/books/OL1M": "public", "/books/OL2M": None}
        args, kwargs = mock_run_solr.call_args
        assert isinstance(args[0], EditionSearchScheme)
        assert args[1] == {"q": "*:*"}
        assert kwargs["rows"] == 10
        assert kwargs["fields"] == ["key", "ebook_access"]
        assert kwargs["sort"] == "ebook_access desc,new"
        assert kwargs["facet"] is False
        assert kwargs["request_label"] == "WORK_EDITIONS_TABLE"
        assert ("fq", "work_key:OL82536W") in kwargs["extra_params"]

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_ebooks_only_adds_filter_query(self, mock_run_solr):
        mock_run_solr.return_value = MagicMock(docs=[], num_found=0, error=None)

        get_solr_edition_access_for_work("/works/OL82536W", ebooks_only=True, limit=10)

        _, kwargs = mock_run_solr.call_args
        fqs = kwargs["extra_params"]
        assert ("fq", "work_key:OL82536W") in fqs
        assert ("fq", "ebook_access:[printdisabled TO *]") in fqs

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_unbounded_limit_sets_high_rows_fixing_1000_cap(self, mock_run_solr):
        mock_run_solr.return_value = MagicMock(docs=[], num_found=0, error=None)

        get_solr_edition_access_for_work("/works/OL82536W", ebooks_only=False, limit=None)

        _, kwargs = mock_run_solr.call_args
        assert kwargs["rows"] == 10000

    @pytest.mark.parametrize(
        ("num_found", "error"),
        [
            (None, None),
            (None, "Solr 503"),
            (0, "Solr error"),
        ],
    )
    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_solr_failure_raises_on_error_response(self, mock_run_solr, num_found, error):
        mock_run_solr.return_value = MagicMock(docs=[], num_found=num_found, error=error)

        with pytest.raises(RuntimeError):
            get_solr_edition_access_for_work("/works/OL82536W", ebooks_only=False, limit=10)

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_empty_work_key_short_circuits(self, mock_run_solr):
        assert get_solr_edition_access_for_work("", ebooks_only=False, limit=10) == {}
        mock_run_solr.assert_not_called()

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_paginated_query_forwards_offset_sort_q_and_returns_num_found(self, mock_run_solr, monkeypatch):
        monkeypatch.setattr(
            "openlibrary.plugins.worksearch.code.language_name_maps",
            lambda: ({"spa": "Spanish"}, {"spanish": "spa"}),
        )
        mock_run_solr.return_value = MagicMock(
            docs=[{"key": "/books/OL5M", "ebook_access": "borrowable"}, {"key": "/books/OL6M"}],
            num_found=279,
            error=None,
        )

        result = query_solr_editions_for_work(
            "/works/OL82536W",
            q="0-851-23456-7 Spanish",
            ebooks_only=True,
            offset=20,
            limit=10,
            sort="old",
        )

        assert result == SolrWorkEditionsResult(ebook_access={"/books/OL5M": "borrowable", "/books/OL6M": None}, num_found=279)
        _, kwargs = mock_run_solr.call_args
        assert kwargs["offset"] == 20
        assert kwargs["rows"] == 10
        assert kwargs["sort"] == "old"
        assert mock_run_solr.call_args.args[1] == {"q": "0851234567 (Spanish OR language:spa)"}

    def test_normalize_edition_table_query_handles_isbns_quotes_and_languages(self, monkeypatch):
        monkeypatch.setattr(
            "openlibrary.plugins.worksearch.code.language_name_maps",
            lambda: ({"fre": "French"}, {"french": "fre"}),
        )
        assert _normalize_edition_table_query("   ") == "*:*"
        assert _normalize_edition_table_query('978-0-439-13636-5 "French Edition" french 2020') == (
            '9780439136365 "French Edition" (french OR language:fre) 2020'
        )
        assert _normalize_edition_table_query("non-fiction") == "non-fiction"


class TestWorkGetSortedEditionsRewire:
    """Verify Work.get_sorted_editions uses Solr keys + get_many hydration with DB fallback."""

    def test_hydrates_full_editions_from_solr_keys_via_get_many(self, mock_site, monkeypatch):
        work = mock_site.quicksave("/works/OL82536W", "/type/work", title="Test Work", edition_count=3)
        mock_site.quicksave(
            "/books/OL1M",
            "/type/edition",
            title="Older IA Edition",
            works=[{"key": work.key}],
            publish_date="2005",
            ocaid="oldia01",
            number_of_pages=250,
        )
        mock_site.quicksave(
            "/books/OL2M",
            "/type/edition",
            title="Newer LibriVox Edition",
            works=[{"key": work.key}],
            publish_date="2020",
            identifiers={"librivox": ["12345"]},
        )
        mock_site.quicksave(
            "/books/OL3M",
            "/type/edition",
            title="Requested Edition",
            works=[{"key": work.key}],
            publish_date="2022",
        )

        token = req_site.set(mock_site)
        try:
            work._solr_data = {"key": work.key}
            work._get_sorted_edition_keys_db = MagicMock()
            monkeypatch.setattr(
                "openlibrary.plugins.upstream.models.get_solr_edition_access_for_work",
                lambda **kw: {"/books/OL2M": None, "/books/OL1M": None},
            )
            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_edition_access", lambda keys: {})
            monkeypatch.setattr(
                lending,
                "get_availability",
                lambda kind, ids: {i: {"status": "open", "identifier": i, "is_readable": True} for i in ids},
            )

            editions = work.get_sorted_editions(limit=10, keys=["/books/OL3M", "/books/OL2M"])
        finally:
            req_site.reset(token)

        work._get_sorted_edition_keys_db.assert_not_called()
        # The requested edition is sorted in by publish year, not left after the Solr results
        assert [e.key for e in editions] == ["/books/OL3M", "/books/OL2M", "/books/OL1M"]
        by_key = {e.key: e for e in editions}
        # Full Infogami Edition attributes & non-IA identifiers remain intact
        assert by_key["/books/OL1M"].number_of_pages == 250
        assert by_key["/books/OL1M"].availability == {"status": "open", "identifier": "oldia01", "is_readable": True}
        assert by_key["/books/OL2M"].identifiers.get("librivox") == ["12345"]

    def test_does_not_fall_back_to_db_when_work_is_in_solr_and_returns_empty(self, mock_site, monkeypatch):
        work = mock_site.quicksave("/works/OL82536W", "/type/work", title="Test Work", edition_count=2)

        token = req_site.set(mock_site)
        try:
            work._solr_data = {"key": work.key}
            work._get_sorted_edition_keys_db = MagicMock(return_value=["/books/OL1M"])
            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_edition_access_for_work", lambda **kw: {})
            monkeypatch.setattr(lending, "get_availability", lambda kind, ids: {})

            editions = work.get_sorted_editions(ebooks_only=True, limit=10)
        finally:
            req_site.reset(token)

        assert editions == []
        work._get_sorted_edition_keys_db.assert_not_called()

    def test_falls_back_to_db_when_work_is_not_in_solr(self, mock_site, monkeypatch):
        work = mock_site.quicksave("/works/OL82536W", "/type/work", title="Test Work", edition_count=2)
        mock_site.quicksave("/books/OL1M", "/type/edition", title="Older DB Edition", works=[{"key": work.key}], publish_date="2005")
        mock_site.quicksave("/books/OL2M", "/type/edition", title="Newer DB Edition", works=[{"key": work.key}], publish_date="2020")

        token = req_site.set(mock_site)
        try:
            work._solr_data = None
            work._get_sorted_edition_keys_db = MagicMock(return_value=["/books/OL1M", "/books/OL2M"])
            mock_solr = MagicMock()
            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_edition_access_for_work", mock_solr)
            monkeypatch.setattr(lending, "get_availability", lambda kind, ids: {})

            editions = work.get_sorted_editions(limit=10)
        finally:
            req_site.reset(token)

        mock_solr.assert_not_called()
        assert [e.key for e in editions] == ["/books/OL2M", "/books/OL1M"]
        work._get_sorted_edition_keys_db.assert_called_once_with(ebooks_only=False, limit=10)

    def test_falls_back_to_db_when_solr_raises_exception(self, mock_site, monkeypatch):
        work = mock_site.quicksave("/works/OL82536W", "/type/work", title="Test Work", edition_count=1)
        mock_site.quicksave("/books/OL3M", "/type/edition", title="DB Fallback Edition", works=[{"key": work.key}])

        token = req_site.set(mock_site)
        try:
            work._solr_data = {"key": work.key}
            work._get_sorted_edition_keys_db = MagicMock(return_value=["/books/OL3M"])

            def fail_solr(**kw):
                raise RuntimeError("Solr connection error")

            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_edition_access_for_work", fail_solr)
            monkeypatch.setattr(lending, "get_availability", lambda kind, ids: {})

            editions = work.get_sorted_editions(limit=10)
        finally:
            req_site.reset(token)

        assert [e.key for e in editions] == ["/books/OL3M"]
        work._get_sorted_edition_keys_db.assert_called_once_with(ebooks_only=False, limit=10)

    def test_falls_back_to_db_cleanly_when_solr_outage_also_breaks_solr_data(self, mock_site, monkeypatch):
        work = mock_site.quicksave("/works/OL82536W", "/type/work", title="Test Work", edition_count=1)
        mock_site.quicksave("/books/OL3M", "/type/edition", title="DB Fallback Edition", works=[{"key": work.key}], ocaid="ia3")

        token = req_site.set(mock_site)
        try:
            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_edition_access_for_work", MagicMock(side_effect=RuntimeError("Solr down")))
            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr", MagicMock(side_effect=RuntimeError("Solr down")))
            monkeypatch.setattr(lending, "get_availability", lambda kind, ids: {})

            editions = work.get_sorted_editions(ebooks_only=True, limit=10)
        finally:
            req_site.reset(token)

        assert [e.key for e in editions] == ["/books/OL3M"]

    def test_work_page_renders_solr_key_hydrated_editions_through_real_templates(self, monkeypatch, mock_site, render_template, request_context_fixture):
        from openlibrary.plugins.upstream import models as upstream_models

        request_context_fixture(lang="en")
        mock_site.quicksave("/works/OL1W", "/type/work", title="Solr Key Render Work", edition_count=1)
        mock_site.quicksave(
            "/books/OL1M",
            "/type/edition",
            title="Solr Key Render Edition",
            works=[{"key": "/works/OL1W"}],
            ocaid="solrkeytest001",
        )

        upstream_models.setup()
        app = web.application()
        app.load({"PATH_INFO": "/works/OL1W", "REQUEST_METHOD": "GET", "HTTP_HOST": "openlibrary.org"})
        web.ctx.site = mock_site
        web.ctx.lang = "en"
        if mock_site.get("/config/edition") is None:
            mock_site.quicksave("/config/edition", "/type/object", classifications=[], roles=[])
        monkeypatch.setattr(delegate, "create_site", lambda: mock_site)
        delegate.initialize_context()
        macro.load_macros("openlibrary", lazy=True)
        web.template.Template.globals["request"] = upstream_utils.Request()

        class _ZeroRow(dict):
            def __missing__(self, key):
                return 0

        fake_db = Mock()
        fake_db.query = Mock(return_value=[_ZeroRow()])
        fake_db.select = Mock(return_value=[_ZeroRow()])
        monkeypatch.setattr(db, "get_db", lambda: fake_db)
        monkeypatch.setattr(mock_site, "versions", lambda q: [web.storage(key=q.get("key"), revision=1, author=None, created=datetime.now())])
        monkeypatch.setattr("openlibrary.core.ia.get_api_response", lambda *a, **kw: {})
        monkeypatch.setattr("openlibrary.core.ratings.Ratings.get_rating_stats_sync", lambda work_id: {"avg_rating": 4.0, "num_ratings": 10})
        monkeypatch.setattr("openlibrary.core.bookshelves.Bookshelves.get_num_users_by_bookshelf_by_work_id_sync", lambda work_id: {})

        async def fake_fetch_observation_count(*args, **kwargs):
            return 0

        monkeypatch.setattr("openlibrary.core.observations.fetch_val", fake_fetch_observation_count)
        monkeypatch.setattr(upstream_code.context, "user", None, raising=False)
        monkeypatch.setattr(lending, "get_availability", lambda kind, ids: {i: {"status": "open", "identifier": i, "is_readable": True} for i in ids})
        monkeypatch.setattr(upstream_models.Work, "_solr_data", {"key": "/works/OL1W"})
        monkeypatch.setattr(
            "openlibrary.plugins.upstream.models.query_solr_editions_for_work",
            lambda **kw: SolrWorkEditionsResult(ebook_access={"/books/OL1M": "public"}, num_found=1),
        )

        html = str(upstream_code.view().GET("/works/OL1W"))
        assert "Solr Key Render Work" in html
        assert 'data-lending-state="open"' in html
        assert 'data-lazy="true"' in html
        assert 'data-total-count="1"' in html

    def test_availability_comes_from_solr_without_asking_archive_org(self, mock_site, monkeypatch):
        work = mock_site.quicksave("/works/OL82536W", "/type/work", title="Test Work", edition_count=2)
        mock_site.quicksave("/books/OL1M", "/type/edition", title="Borrowable", works=[{"key": work.key}], ocaid="borrowable01")
        mock_site.quicksave("/books/OL2M", "/type/edition", title="Requested", works=[{"key": work.key}], ocaid="public01")

        token = req_site.set(mock_site)
        try:
            work._solr_data = {"key": work.key}
            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_edition_access_for_work", lambda **kw: {"/books/OL1M": "borrowable"})
            # The requested edition fell outside the work's limited result
            monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_edition_access", lambda keys: dict.fromkeys(keys, "public"))
            asked = []
            monkeypatch.setattr(lending, "get_availability", lambda kind, ids: asked.extend(ids) or {})

            editions = work.get_sorted_editions(limit=1, keys=["/books/OL2M"])
        finally:
            req_site.reset(token)

        assert asked == []
        assert {e.key: e.availability["status"] for e in editions} == {"/books/OL1M": "borrow_available", "/books/OL2M": "open"}


def test_get_solr_scan_access_maps_each_scan_to_its_editions_access():
    docs = [
        {"key": "/books/OL1M", "ia": ["lentscan"], "ebook_access": "borrowable"},
        {"key": "/books/OL2M", "ia": ["openscan"], "ebook_access": "public"},
        {"key": "/books/OL3M", "ia": ["openscan"], "ebook_access": "public"},
    ]
    with patch("openlibrary.plugins.worksearch.code.run_solr_query", return_value=MagicMock(docs=docs, num_found=3, error=None)) as query:
        assert get_solr_scan_access(["lentscan", "openscan"]) == {"lentscan": "borrowable", "openscan": "public"}

    assert query.call_args.kwargs["extra_params"] == [("fq", "{!terms f=ia}lentscan,openscan")]
