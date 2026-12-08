"""Tests for Solr-backed editions table and Work.get_sorted_editions rewiring."""

from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

import pytest
import web

from infogami.utils import delegate, macro
from openlibrary.core import db, lending
from openlibrary.plugins.upstream import code as upstream_code
from openlibrary.plugins.upstream import utils as upstream_utils
from openlibrary.plugins.upstream.models import Work
from openlibrary.plugins.worksearch.code import (
    EDITION_TABLE_FIELDS,
    SolrEditionWrapper,
    _fetch_work_editions_solr_raw,
    get_solr_editions_for_work,
)
from openlibrary.plugins.worksearch.schemes.editions import EditionSearchScheme
from openlibrary.utils.request_context import site as req_site


class TestSolrEditionWrapper:
    """Unit tests for SolrEditionWrapper."""

    def test_from_solr_doc_full_mapping(self):
        raw_doc = {
            "key": "/books/OL12345M",
            "work_key": ["OL82536W"],
            "title": "A Great Edition",
            "subtitle": "An Epic Tale",
            "publisher": ["Penguin Books", "Random House"],
            "publish_date": ["October 2001"],
            "publish_year": [2001],
            "format": ["Paperback"],
            "edition_name": ["First Edition"],
            "oclc": ["12345678"],
            "language": ["eng"],
            "cover_i": 999999,
            "isbn": ["123456789X", "9781234567897"],
            "ebook_access": "borrowable",
            "has_fulltext": True,
            "ia": ["greatepic0000unse"],
        }

        wrapper = SolrEditionWrapper.from_solr_doc(raw_doc)

        assert wrapper.key == "/books/OL12345M"
        assert wrapper.title == "A Great Edition"
        assert wrapper.subtitle == "An Epic Tale"
        assert wrapper.publishers == ["Penguin Books", "Random House"]
        assert wrapper.publisher == ["Penguin Books", "Random House"]
        assert wrapper.publish_date == "October 2001"
        assert wrapper.publish_year == [2001]
        assert wrapper.get_publish_year() == 2001
        assert wrapper.physical_format == "Paperback"
        assert wrapper.edition_name == "First Edition"
        assert wrapper.oclc_numbers == ["12345678"]
        assert wrapper.oclc == ["12345678"]
        assert len(wrapper.languages) == 1
        assert wrapper.languages[0].key == "/languages/eng"
        assert wrapper.languages[0].name == "eng"
        assert wrapper.get_isbn10() == "123456789X"
        assert wrapper.get_isbn13() == "9781234567897"
        assert wrapper.ocaid == "greatepic0000unse"
        assert wrapper.has_fulltext is True
        assert wrapper.availability == {"status": "borrow_available", "identifier": "greatepic0000unse"}

        # Dict / Storage protocol compatibility
        assert wrapper["key"] == "/books/OL12345M"
        assert wrapper.get("title") == "A Great Edition"
        assert isinstance(wrapper, dict)
        assert len(dict(wrapper)) > 10

        # Safe attribute lookup (does not raise AttributeError)
        assert wrapper.volumes == []
        assert wrapper.nonexistent_field is None
        assert wrapper.get_authors() == []
        assert wrapper.is_fake_record() is False
        assert wrapper.get_cover_aspect_ratio() is None

        # URLs
        assert "/books/OL12345M" in wrapper.url()
        assert wrapper.get_ia_download_link() == "https://archive.org/download/greatepic0000unse"
        assert "999999-S.jpg" in wrapper.get_cover_url("S")
        assert wrapper.is_access_restricted() is False

    def test_from_solr_doc_empty_fallback(self):
        wrapper = SolrEditionWrapper.from_solr_doc({})

        assert wrapper.key == ""
        assert wrapper.title == ""
        assert wrapper.publishers == []
        assert wrapper.publish_date == ""
        assert wrapper.publish_year is None
        assert wrapper.get_publish_year() is None
        assert wrapper.get_isbn10() is None
        assert wrapper.get_isbn13() is None
        assert wrapper.physical_format == ""
        assert wrapper.availability == {"status": "none"}
        assert wrapper.get_cover_url("M") == "/static/images/icons/avatar_book-sm.png"
        assert wrapper.get_ia_download_link() == ""

    def test_from_solr_doc_public_and_printdisabled_access(self):
        pub_wrapper = SolrEditionWrapper.from_solr_doc({"ebook_access": "public", "ia": ["publicscan01"]})
        assert pub_wrapper.availability == {"status": "open", "identifier": "publicscan01"}
        assert pub_wrapper.is_access_restricted() is False

        pd_wrapper = SolrEditionWrapper.from_solr_doc({"ebook_access": "printdisabled", "ia": ["pdscan01"]})
        assert pd_wrapper.availability == {"status": "borrow_available", "identifier": "pdscan01"}
        assert pd_wrapper.is_access_restricted() is True

    def test_get_publish_year_regex_fallback(self):
        wrapper = SolrEditionWrapper.from_solr_doc({"publish_date": ["Published in 1984 by George"]})
        assert wrapper.get_publish_year() == 1984


class TestFetchWorkEditionsSolrRaw:
    """Unit tests for _fetch_work_editions_solr_raw."""

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_fetch_work_editions_defaults(self, mock_run_solr):
        mock_run_solr.return_value = MagicMock(docs=[{"key": "/books/OL1M", "title": "Edition 1"}])

        docs = _fetch_work_editions_solr_raw("OL82536W")

        assert len(docs) == 1
        assert docs[0]["key"] == "/books/OL1M"
        mock_run_solr.assert_called_once()
        args, kwargs = mock_run_solr.call_args

        assert isinstance(args[0], EditionSearchScheme)
        assert args[1] == {"q": "*:*"}
        assert kwargs["offset"] == 0
        assert kwargs["rows"] == 10
        assert kwargs["fields"] == EDITION_TABLE_FIELDS
        assert kwargs["sort"] == "new"
        assert kwargs["facet"] is False
        assert kwargs["request_label"] == "WORK_EDITIONS_TABLE"
        assert ("fq", 'work_key:"OL82536W"') in kwargs["extra_params"]

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_fetch_work_editions_ebooks_only(self, mock_run_solr):
        mock_run_solr.return_value = MagicMock(docs=[])

        _fetch_work_editions_solr_raw("/works/OL82536W/", ebooks_only=True, limit=5)

        _, kwargs = mock_run_solr.call_args
        assert kwargs["rows"] == 5
        assert ("fq", 'work_key:"OL82536W"') in kwargs["extra_params"]
        assert ("fq", "(has_fulltext:true OR ebook_access:(public OR borrowable OR printdisabled))") in kwargs["extra_params"]

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    def test_fetch_work_editions_unbounded_limit_fixes_7233(self, mock_run_solr):
        mock_run_solr.return_value = MagicMock(docs=[])

        # limit=None corresponds to mode="all"
        _fetch_work_editions_solr_raw("OL82536W", limit=None)

        _, kwargs = mock_run_solr.call_args
        # Bypasses 1000 limit, requests up to 10000 editions from Solr
        assert kwargs["rows"] == 10000


class TestGetSolrEditionsForWork:
    """Unit tests for get_solr_editions_for_work."""

    @patch("openlibrary.plugins.worksearch.code.get_cached_work_editions_raw")
    def test_uses_memcache_for_bounded_queries(self, mock_cached_raw):
        mock_cached_raw.return_value = [{"key": "/books/OL1M", "title": "Cached Edition"}]

        editions = get_solr_editions_for_work("/works/OL82536W", limit=10)

        assert len(editions) == 1
        assert isinstance(editions[0], SolrEditionWrapper)
        assert editions[0].key == "/books/OL1M"
        mock_cached_raw.assert_called_once_with("OL82536W", False, 10, "new")

    @patch("openlibrary.plugins.worksearch.code._fetch_work_editions_solr_raw")
    def test_bypasses_memcache_for_mode_all(self, mock_raw):
        mock_raw.return_value = [{"key": "/books/OL1M", "title": "Direct Edition"}]

        editions = get_solr_editions_for_work("OL82536W", limit=None)

        assert len(editions) == 1
        mock_raw.assert_called_once_with("OL82536W", False, None, "new")

    @patch("openlibrary.plugins.worksearch.code.run_solr_query")
    @patch("openlibrary.plugins.worksearch.code.get_cached_work_editions_raw")
    def test_fetches_missing_requested_keys(self, mock_cached_raw, mock_run_solr):
        mock_cached_raw.return_value = [{"key": "/books/OL1M", "title": "Top Edition", "publish_year": [2010]}]
        mock_run_solr.return_value = MagicMock(docs=[{"key": "/books/OL999M", "title": "Missing Requested", "publish_year": [2020]}])

        editions = get_solr_editions_for_work(
            "OL82536W",
            limit=10,
            keys=["/books/OL999M"],
        )

        assert len(editions) == 2
        keys = [e.key for e in editions]
        assert "/books/OL1M" in keys
        assert "/books/OL999M" in keys
        # Editions are sorted by publish year descending
        assert editions[0].key == "/books/OL999M"

    @patch("openlibrary.core.lending.get_availability")
    @patch("openlibrary.plugins.worksearch.code.get_cached_work_editions_raw")
    def test_attaches_lending_availability(self, mock_cached_raw, mock_get_availability):
        mock_cached_raw.return_value = [
            {"key": "/books/OL1M", "title": "Scanned Book", "ocaid": "scanned01", "publish_year": [2010]},
            {"key": "/books/OL2M", "title": "Physical Book", "publish_year": [2015]},
        ]
        mock_get_availability.return_value = {"scanned01": {"status": "open", "identifier": "scanned01", "is_readable": True}}

        editions = get_solr_editions_for_work("OL82536W", limit=10)

        assert len(editions) == 2
        mock_get_availability.assert_called_once_with("identifier", ["scanned01"])
        ed_scanned = next(e for e in editions if e.key == "/books/OL1M")
        ed_physical = next(e for e in editions if e.key == "/books/OL2M")
        assert ed_scanned.availability == {"status": "open", "identifier": "scanned01", "is_readable": True}
        assert ed_physical.availability == {"status": "none"}


class TestWorkGetSortedEditionsRewire:
    """Unit tests verifying Work.get_sorted_editions Solr integration and DB fallback."""

    @patch("openlibrary.plugins.upstream.models.get_solr_editions_for_work")
    def test_returns_solr_editions_when_available(self, mock_get_solr):
        mock_solr_ed = SolrEditionWrapper.from_solr_doc({"key": "/books/OL1M", "title": "Solr Edition"})
        mock_get_solr.return_value = [mock_solr_ed]

        work = Work(None, "works/OL82536W")
        work._get_sorted_editions_db = MagicMock()

        editions = work.get_sorted_editions(limit=10)

        assert editions == [mock_solr_ed]
        mock_get_solr.assert_called_once_with(
            work_key="works/OL82536W",
            ebooks_only=False,
            limit=10,
            keys=None,
        )
        work._get_sorted_editions_db.assert_not_called()

    @patch("openlibrary.plugins.upstream.models.get_solr_editions_for_work")
    def test_falls_back_to_db_when_solr_returns_empty(self, mock_get_solr):
        mock_get_solr.return_value = []

        work = Work(None, "works/OL82536W")
        mock_db_ed = MagicMock(key="/books/OL2M")
        work._get_sorted_editions_db = MagicMock(return_value=[mock_db_ed])

        editions = work.get_sorted_editions(limit=10)

        assert editions == [mock_db_ed]
        work._get_sorted_editions_db.assert_called_once_with(
            ebooks_only=False,
            limit=10,
            keys=None,
        )

    @patch("openlibrary.plugins.upstream.models.get_solr_editions_for_work")
    def test_falls_back_to_db_when_solr_raises_exception(self, mock_get_solr):
        mock_get_solr.side_effect = RuntimeError("Solr connection error")

        work = Work(None, "works/OL82536W")
        mock_db_ed = MagicMock(key="/books/OL3M")
        work._get_sorted_editions_db = MagicMock(return_value=[mock_db_ed])

        editions = work.get_sorted_editions(limit=10)

        assert editions == [mock_db_ed]
        work._get_sorted_editions_db.assert_called_once_with(
            ebooks_only=False,
            limit=10,
            keys=None,
        )


class TestPrepareBookPageSolrPromotion:
    """Verify prepare_book_page promotes SolrEditionWrapper primary edition and renders safely."""

    def test_solr_wrapper_exposes_template_safe_methods(self):
        ed = SolrEditionWrapper.from_solr_doc({"key": "/books/OL1M", "title": "Solr Edition"})
        assert ed.get_table_of_contents() is None
        assert ed.get_classifications().multi_items() == []
        assert ed.get_identifiers().multi_items() == []
        assert ed.get_authors() == []
        assert ed.is_fake_record() is False

    def test_solr_wrapper_populates_isbn_lists(self):
        ed = SolrEditionWrapper.from_solr_doc({"key": "/books/OL1M", "isbn": ["0-14-032872-6", "978-0-14-032872-1", "9780141036144"]})
        assert ed.isbn_10 == ["0140328726"]
        assert ed.isbn_13 == ["9780140328721", "9780141036144"]
        assert ed.get_isbn10() == "0140328726"
        assert ed.get_isbn13() == "9780140328721"

    def test_solr_wrapper_download_links_and_lccn(self):
        ed = SolrEditionWrapper.from_solr_doc({"key": "/books/OL1M", "ia": ["item123"], "lccn": ["2001023456"]})
        assert ed.lccn == ["2001023456"]
        assert ed.get_ia_download_link() == "https://archive.org/download/item123"
        assert ed.get_ia_download_link(".pdf") == "https://archive.org/download/item123/item123.pdf"
        assert ed.get_ia_download_link("_djvu.txt") == "https://archive.org/download/item123/item123_djvu.txt"

    @patch("openlibrary.plugins.upstream.models.get_solr_editions_for_work")
    def test_get_sorted_editions_use_solr_false_skips_solr(self, mock_get_solr):
        work = Work(None, "works/OL82536W")
        mock_db_ed = MagicMock(key="/books/OL4M")
        work._get_sorted_editions_db = MagicMock(return_value=[mock_db_ed])

        editions = work.get_sorted_editions(keys=["/books/OL5M"], use_solr=False)

        assert editions == [mock_db_ed]
        mock_get_solr.assert_not_called()
        work._get_sorted_editions_db.assert_called_once_with(ebooks_only=False, limit=None, keys=["/books/OL5M"])

    def test_contribute_get_sibling_editions_bypasses_solr(self):
        from openlibrary.plugins.openlibrary.contribute import get_sibling_editions

        mock_work = MagicMock()
        sib = web.storage(key="/books/OL2M", number_of_pages=320)
        curr = web.storage(key="/books/OL1M", works=[mock_work])
        mock_work.get_sorted_editions.return_value = [curr, sib]

        siblings = get_sibling_editions(curr)

        assert siblings == [sib]
        mock_work.get_sorted_editions.assert_called_once_with(keys=["/books/OL1M"], use_solr=False)

    def test_primary_solr_edition_promoted_via_site_get(self):
        solr_ed = SolrEditionWrapper.from_solr_doc({"key": "/books/OL1M", "title": "Solr Edition", "ia": ["ia1"], "ebook_access": "public"})
        solr_ed.availability = {"status": "open", "identifier": "ia1", "is_readable": True}

        work = web.storage(key="/works/OL1W", type=web.storage(key="/type/work"), works=[], edition_count=1)
        work.get_sorted_editions = MagicMock(return_value=[solr_ed])

        promoted_db_ed = web.storage(key="/books/OL1M", ocaid="ia1", title="DB Edition")
        fake_site = MagicMock()
        fake_site.get.return_value = promoted_db_ed

        token = req_site.set(fake_site)
        try:
            with patch.object(lending, "get_lending_state", return_value="open"):
                ctx = upstream_code.prepare_book_page(work, {}, user=None)
        finally:
            req_site.reset(token)

        fake_site.get.assert_called_once_with("/books/OL1M")
        assert ctx.edition is promoted_db_ed
        assert ctx.editions == [solr_ed]

    def _setup_work_render(self, monkeypatch, mock_site, request_context_fixture):
        from openlibrary.plugins.upstream import models as upstream_models

        request_context_fixture(lang="en")
        mock_site.quicksave("/works/OL1W", "/type/work", title="Solr Render Work", edition_count=1)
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

    def test_work_page_renders_solr_backed_primary_edition_through_real_templates(self, monkeypatch, mock_site, render_template, request_context_fixture):
        self._setup_work_render(monkeypatch, mock_site, request_context_fixture)
        mock_site.quicksave(
            "/books/OL1M",
            "/type/edition",
            title="Solr Render Edition",
            works=[{"key": "/works/OL1W"}],
            ocaid="solrtest001",
        )
        solr_ed = SolrEditionWrapper.from_solr_doc({"key": "/books/OL1M", "title": "Solr Render Edition", "ia": ["solrtest001"], "publish_year": [2022]})
        solr_ed.availability = {"status": "open", "identifier": "solrtest001", "is_readable": True}
        monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_editions_for_work", lambda **kw: [solr_ed])

        html = str(upstream_code.view().GET("/works/OL1W"))
        assert "Solr Render Work" in html
        assert 'data-lending-state="open"' in html

    def test_work_page_renders_unpromoted_solr_edition_with_download_options(self, monkeypatch, mock_site, render_template, request_context_fixture):
        self._setup_work_render(monkeypatch, mock_site, request_context_fixture)
        # /books/OL999M is intentionally absent from mock_site so site.get() returns None,
        # forcing an unpromoted SolrEditionWrapper through view.html and download_options.
        solr_ed = SolrEditionWrapper.from_solr_doc(
            {
                "key": "/books/OL999M",
                "work_key": ["OL1W"],
                "title": "Unpromoted Solr Edition",
                "ia": ["unpromoted001"],
                "ebook_access": "public",
                "publish_year": [2023],
            }
        )
        solr_ed.availability = {"status": "open", "identifier": "unpromoted001", "is_readable": True}
        monkeypatch.setattr("openlibrary.plugins.upstream.models.get_solr_editions_for_work", lambda **kw: [solr_ed])

        html = str(upstream_code.view().GET("/works/OL1W"))
        assert "Solr Render Work" in html
        assert "https://archive.org/download/unpromoted001/unpromoted001.pdf" in html


class TestFetchEditionsEbooksParam:
    """Verify ?ebooks query parameter handling in _fetch_editions and prepare_book_page."""

    @pytest.mark.parametrize(
        ("mode", "ebooks", "edition_count", "expected_ebooks_only", "expected_limit"),
        [
            (None, "true", 2, True, None),
            (None, "TRUE", 2, True, None),
            (None, "1", 2, True, None),
            ("all", "true", 25, True, None),
            (None, "false", 2, False, 10),
            (None, "0", 2, False, 10),
            (None, "garbage", 2, False, 10),
            ("all", "false", 25, False, None),
        ],
    )
    def test_fetch_editions_ebooks_flag(self, mode, ebooks, edition_count, expected_ebooks_only, expected_limit):
        mock_ed = SolrEditionWrapper.from_solr_doc({"key": "/books/OL1M", "title": "Ed"})
        work = web.storage(key="/works/OL1W", type=web.storage(key="/type/work"), edition_count=edition_count)
        work.get_sorted_editions = MagicMock(return_value=[mock_ed])

        editions, editions_limit = upstream_code._fetch_editions(work, None, None, None, mode, ebooks=ebooks)

        assert editions == [mock_ed]
        assert editions_limit is expected_limit
        if expected_ebooks_only:
            work.get_sorted_editions.assert_called_once_with(ebooks_only=True, limit=expected_limit, keys=None)
        else:
            work.get_sorted_editions.assert_called_once_with(limit=expected_limit, keys=None)

    def test_prepare_book_page_propagates_ebooks_query_param(self):
        mock_ed = web.storage(key="/books/OL1M", ocaid="ia1", availability={"status": "open"})
        work = web.storage(key="/works/OL1W", type=web.storage(key="/type/work"), works=[], edition_count=2)
        work.get_sorted_editions = MagicMock(return_value=[mock_ed])

        with patch.object(lending, "get_lending_state", return_value="open"):
            ctx = upstream_code.prepare_book_page(work, {"ebooks": "true"}, user=None)

        assert ctx.editions_limit is None
        work.get_sorted_editions.assert_called_once_with(ebooks_only=True, limit=None, keys=None)
