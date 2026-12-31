import json
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlencode

import pytest
import web
from starlette.datastructures import URL

from openlibrary.plugins.openlibrary import lists as legacy_lists
from openlibrary.plugins.openlibrary.lists import ListRecord
from openlibrary.utils.request_context import site as request_site


class TestListRecord:
    def test_from_input_no_data(self):
        with (
            patch("web.input") as mock_web_input,
            patch("web.data") as mock_web_data,
        ):
            mock_web_data.return_value = b""
            mock_web_input.return_value = {
                "key": None,
                "name": "foo",
                "description": "bar",
                "seeds": [],
            }
            assert ListRecord.from_input() == ListRecord(
                key=None,
                name="foo",
                description="bar",
                seeds=[],
            )

    def test_from_input_with_data(self):
        with (
            patch("web.input") as mock_web_input,
            patch("web.data") as mock_web_data,
            patch("web.ctx") as mock_web_ctx,
        ):
            mock_web_ctx.env = {}
            mock_web_data.return_value = b"key=/lists/OL1L&name=foo+data&description=bar&seeds--0--key=/books/OL1M&seeds--1--key=/books/OL2M"
            mock_web_input.return_value = {
                "key": None,
                "name": "foo",
                "description": "bar",
                "seeds": [],
            }
            assert ListRecord.from_input() == ListRecord(
                key="/lists/OL1L",
                name="foo data",
                description="bar",
                seeds=[{"key": "/books/OL1M"}, {"key": "/books/OL2M"}],
            )

    def test_from_input_with_json_data(self):
        with (
            patch("web.input") as mock_web_input,
            patch("web.data") as mock_web_data,
            patch("web.ctx") as mock_web_ctx,
        ):
            mock_web_ctx.env = {"CONTENT_TYPE": "application/json"}
            mock_web_data.return_value = json.dumps(
                {
                    "name": "foo data",
                    "description": "bar",
                    "seeds": [{"key": "/books/OL1M"}, {"key": "/books/OL2M"}],
                }
            ).encode("utf-8")
            mock_web_input.return_value = {
                "key": None,
                "name": "foo",
                "description": "bar",
                "seeds": [],
            }
            assert ListRecord.from_input() == ListRecord(
                key=None,
                name="foo data",
                description="bar",
                seeds=[{"key": "/books/OL1M"}, {"key": "/books/OL2M"}],
            )

    SEED_TESTS: tuple = (
        ([], []),
        (["OL1M"], [{"key": "/books/OL1M"}]),
        (["OL1M", "OL2M"], [{"key": "/books/OL1M"}, {"key": "/books/OL2M"}]),
        (["OL1M,OL2M"], [{"key": "/books/OL1M"}, {"key": "/books/OL2M"}]),
    )

    @pytest.mark.parametrize(("seeds", "expected"), SEED_TESTS)
    def test_from_input_seeds(self, seeds, expected):
        with (
            patch("web.input") as mock_web_input,
            patch("web.data") as mock_web_data,
        ):
            mock_web_data.return_value = b""
            mock_web_input.return_value = {
                "key": None,
                "name": "foo",
                "description": "bar",
                "seeds": seeds,
            }
            assert ListRecord.from_input() == ListRecord(
                key=None,
                name="foo",
                description="bar",
                seeds=expected,
            )

    def test_normalize_input_seed(self):
        f = ListRecord.normalize_input_seed

        assert f("/books/OL1M") == {"key": "/books/OL1M"}
        assert f({"key": "/books/OL1M"}) == {"key": "/books/OL1M"}
        assert f("/subjects/love") == "subject:love"
        assert f("subject:love") == "subject:love"

    def test_normalize_input_seed_with_blank_key(self):
        """Test that normalize_input_seed rejects blank keys.

        Blank keys should raise a ValueError instead of
        being accepted and passed through to the database.
        """
        f = ListRecord.normalize_input_seed

        # Blank keys should now raise ValueError
        with pytest.raises(ValueError, match="Seed key cannot be empty"):
            f({"key": ""})

        # Valid keys should still work
        assert f({"key": "/books/OL1M"}) == {"key": "/books/OL1M"}

    def test_from_input_rejects_blank_keys(self):
        """Test that form submission rejects seeds with blank keys.

        Attempting to submit a form with blank keys
        should raise a ValueError during normalization.
        """
        with (
            patch("web.input") as mock_web_input,
            patch("web.data") as mock_web_data,
        ):
            mock_web_data.return_value = b""
            mock_web_input.return_value = {
                "key": None,
                "name": "foo",
                "description": "bar",
                "seeds": [
                    {"key": "/books/OL1M"},  # valid
                    {"key": ""},  # blank key - should raise error
                    {"key": "/books/OL2M"},  # valid
                ],
            }
            # Blank keys should now raise ValueError during normalization
            with pytest.raises(ValueError, match="Seed key cannot be empty"):
                ListRecord.from_input()


@pytest.mark.parametrize(
    ("seed", "expected", "error_match"),
    [
        pytest.param("/subjects/foo", "subject", None, id="subjects-path"),
        pytest.param("/authors/OL1A", "author", None, id="authors-path"),
        pytest.param("/works/OL1W", "work", None, id="works-path"),
        pytest.param("/books/OL1M", "edition", None, id="books-path"),
        pytest.param("subject:ibm_database_2.", "subject", None, id="subject-raw-string"),
        pytest.param("place:london", "subject", None, id="place-raw-string"),
        pytest.param("person:jane_austen", "subject", None, id="person-raw-string"),
        pytest.param("time:20th_century", "subject", None, id="time-raw-string"),
        pytest.param("", None, "Seed key cannot be empty", id="empty-string"),
        pytest.param("/people/alice", None, "Invalid seed key", id="invalid-path-prefix"),
        pytest.param("/lists/OL1L", None, "Invalid seed key", id="invalid-list-path"),
    ],
)
def test_seed_key_to_seed_type(seed, expected, error_match):
    if error_match:
        with pytest.raises(ValueError, match=error_match):
            legacy_lists.seed_key_to_seed_type(seed)
    else:
        assert legacy_lists.seed_key_to_seed_type(seed) == expected


class FakePreviewList:
    def __init__(self, key):
        self.key = key

    def preview(self):
        return {"key": self.key}


class FakeListsDoc:
    def __init__(self, count):
        self._lists = [FakePreviewList(f"/people/alice/lists/OL{index}L") for index in range(count)]

    def get_lists(self, limit=50, offset=0):
        return self._lists[offset : offset + limit]


class TestBuildPaginationLinks:
    """Tests for build_pagination_links function."""

    def test_first_page_has_next_no_prev(self):
        """First page with more results should have next, no prev."""
        links = legacy_lists.build_pagination_links(URL("/people/alice/lists.json"), total=60, count=50, offset=0, limit=50)
        assert links == {
            "next": "/people/alice/lists.json?limit=50&offset=50",
        }

    def test_middle_page_has_both_next_and_prev(self):
        """A middle paginated page should have both next and prev."""
        links = legacy_lists.build_pagination_links(URL("/people/alice/lists.json"), total=60, count=25, offset=25, limit=25)
        assert links == {
            "next": "/people/alice/lists.json?limit=25&offset=50",
            "prev": "/people/alice/lists.json?limit=25&offset=0",
        }

    def test_last_page_has_prev_no_next(self):
        """Last page should have prev, no next."""
        links = legacy_lists.build_pagination_links(URL("/people/alice/lists.json"), total=60, count=10, offset=50, limit=50)
        assert links == {
            "prev": "/people/alice/lists.json?limit=50&offset=0",
        }

    def test_single_page_no_pagination(self):
        """When results fit on one page, no pagination links."""
        links = legacy_lists.build_pagination_links(URL("/people/alice/lists.json"), total=30, count=30, offset=0, limit=50)
        assert links == {}

    def test_empty_results_no_pagination(self):
        """When there are no results, no pagination links."""
        links = legacy_lists.build_pagination_links(URL("/people/alice/lists.json"), total=0, count=0, offset=0, limit=50)
        assert links == {}

    def test_prev_offset_never_negative(self):
        """Prev offset should be 0, not negative, when offset < limit."""
        links = legacy_lists.build_pagination_links(URL("/people/alice/lists.json"), total=100, count=5, offset=5, limit=50)
        assert links["prev"] == "/people/alice/lists.json?limit=50&offset=0"

    def test_works_with_custom_endpoint_path(self):
        """Should work with any endpoint path (e.g., seed paths without .json)."""
        links = legacy_lists.build_pagination_links(URL("/people/alice/lists"), total=60, count=50, offset=0, limit=50)
        assert links == {
            "next": "/people/alice/lists?limit=50&offset=50",
        }

    def test_uses_count_not_limit_for_determining_more(self):
        """Pagination 'next' should depend on count returned, not limit."""
        # Even with limit=50, if only 5 items returned and total=60, there's more
        links = legacy_lists.build_pagination_links(URL("/works/OL42W/lists.json"), total=60, count=5, offset=0, limit=50)
        assert links == {
            "next": "/works/OL42W/lists.json?limit=50&offset=50",
        }


def test_get_lists_data_uses_lists_json_path_for_pagination_links():
    doc = FakeListsDoc(60)
    mock_site = Mock()
    mock_site.get.return_value = doc

    with patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context:
        mock_site_context.get.return_value = mock_site

        data = legacy_lists.lists_json.get_lists_data(
            "/people/alice",
            limit=50,
            offset=0,
            query_path="/people/alice/lists.json",
        )

    assert data["links"]["self"] == "/people/alice"
    assert data["links"]["next"] == "/people/alice/lists.json?limit=50&offset=50"


def _make_seed(key, type_, document=None):
    return SimpleNamespace(key=key, type=type_, document=document, notes=None, last_update=None)


class TestSortListSeeds:
    def test_recently_added_reverses_list_order(self):
        seeds = [
            SimpleNamespace(key="/works/OL1W", type="work", title="First"),
            SimpleNamespace(key="/works/OL2W", type="work", title="Second"),
            SimpleNamespace(key="/works/OL3W", type="work", title="Third"),
        ]

        assert legacy_lists.sort_list_seeds(seeds, "added") == seeds[::-1]
        assert seeds[0].title == "First"

    def test_title_sorts_books_case_insensitively_and_stably(self):
        banana = SimpleNamespace(key="/works/OL1W", type="work", title="Banana")
        apple = SimpleNamespace(key="/books/OL2M", type="edition", title="apple")
        duplicate = SimpleNamespace(key="/works/OL3W", type="work", title="APPLE")

        assert legacy_lists.sort_list_seeds([banana, apple, duplicate], "title") == [apple, duplicate, banana]

    def test_title_sorts_accented_letters_with_their_base_letter(self):
        zola = SimpleNamespace(key="/works/OL1W", type="work", title="Zola")
        emile = SimpleNamespace(key="/works/OL2W", type="work", title="Émile")
        apple = SimpleNamespace(key="/works/OL3W", type="work", title="Apple")

        assert legacy_lists.sort_list_seeds([zola, emile, apple], "title") == [apple, emile, zola]

    def test_title_keeps_non_books_after_books_in_list_order(self):
        author = SimpleNamespace(key="/authors/OL1A", type="author", title="Author")
        book = SimpleNamespace(key="/works/OL2W", type="work", title="Book")
        subject = SimpleNamespace(key="subject:books", type="subject", title="Subject")

        assert legacy_lists.sort_list_seeds([author, book, subject], "title") == [book, author, subject]

    @pytest.mark.parametrize("malformed_title", [["Banana"], 42, SimpleNamespace(key="/x")])
    def test_title_tolerates_non_string_titles(self, malformed_title):
        malformed = SimpleNamespace(key="/works/OL1W", type="work", title=malformed_title)
        valid = SimpleNamespace(key="/works/OL2W", type="work", title="Apple")

        assert malformed in legacy_lists.sort_list_seeds([malformed, valid], "title")

    def test_last_modified_sorts_newest_first_and_tolerates_missing_dates(self):
        older = SimpleNamespace(key="/works/OL1W", type="work", last_update=datetime(2020, 1, 1))
        undated = SimpleNamespace(key="subject:books", type="subject", last_update=None)
        newer = SimpleNamespace(key="/works/OL2W", type="work", last_update=datetime(2024, 1, 1))

        result = legacy_lists.sort_list_seeds([older, undated, newer], "last_modified")

        assert result.index(newer) < result.index(older)
        assert undated in result

    @pytest.mark.parametrize("sort", [None, "index", "bogus"])
    def test_other_sorts_preserve_list_order(self, sort):
        seeds = [
            SimpleNamespace(key="/works/OL1W", type="work", title="Zebra"),
            SimpleNamespace(key="/works/OL2W", type="work", title="Apple"),
        ]

        assert legacy_lists.sort_list_seeds(seeds, sort) == seeds


class TestResolveListViewItems:
    """Seeds resolve to Solr docs, with availability from Solr's ebook_access."""

    @pytest.fixture(autouse=True)
    def no_archive_org(self, monkeypatch):
        """The list page never waits on archive.org for availability."""
        for name in ("get_availability", "get_availability_async"):
            monkeypatch.setattr(f"openlibrary.core.lending.{name}", Mock(side_effect=AssertionError("asked archive.org")))

    def test_empty_seeds_skips_solr(self, monkeypatch):
        solr_mock = Mock()
        edition_access_mock = Mock()
        monkeypatch.setattr(legacy_lists, "get_solr_works", solr_mock)
        monkeypatch.setattr(legacy_lists, "get_solr_edition_access", edition_access_mock)

        assert legacy_lists._resolve_list_view_items([]) == []
        solr_mock.assert_not_called()
        edition_access_mock.assert_not_called()

    def test_work_seed_takes_its_first_solr_editions_availability(self, monkeypatch):
        edition = {"key": "/books/OL1M", "ia": ["lentscan"], "ebook_access": "borrowable"}
        work_doc = {"key": "/works/OL1W", "ebook_access": "public", "editions": {"docs": [edition]}}
        seed = _make_seed("/works/OL1W", "work")
        monkeypatch.setattr(legacy_lists, "get_solr_works", Mock(return_value={"/works/OL1W": work_doc}))
        edition_access_mock = Mock()
        monkeypatch.setattr(legacy_lists, "get_solr_edition_access", edition_access_mock)

        [item] = legacy_lists._resolve_list_view_items([seed])

        assert item.seed is seed
        assert item.doc == work_doc
        assert item.availability["identifier"] == "lentscan"
        assert item.availability["status"] == "borrow_available"
        assert item.availability["from_ebook_access"]
        edition_access_mock.assert_not_called()

    def test_work_seed_without_editions_uses_the_work_doc(self, monkeypatch):
        work_doc = {"key": "/works/OL1W", "ia": ["openscan"], "ebook_access": "public"}
        monkeypatch.setattr(legacy_lists, "get_solr_works", Mock(return_value={"/works/OL1W": work_doc}))

        [item] = legacy_lists._resolve_list_view_items([_make_seed("/works/OL1W", "work")])

        assert item.availability["identifier"] == "openscan"
        assert item.availability["status"] == "open"

    def test_edition_seed_takes_ebook_access_from_solrs_edition_index(self, monkeypatch):
        edition = {"key": "/books/OL2M", "ocaid": "editionscan"}
        seed = _make_seed("/books/OL2M", "edition", document=edition)
        solr_mock = Mock(return_value={})
        monkeypatch.setattr(legacy_lists, "get_solr_works", solr_mock)
        monkeypatch.setattr(legacy_lists, "get_solr_edition_access", Mock(return_value={"/books/OL2M": "borrowable"}))

        [item] = legacy_lists._resolve_list_view_items([seed])

        solr_mock.assert_called_once_with(set(), editions=True, request_label="LIST_SEEDS")
        assert item.doc == edition
        assert item.availability["identifier"] == "editionscan"
        assert item.availability["status"] == "borrow_available"

    @pytest.mark.parametrize("edition_access", [Mock(return_value={}), Mock(side_effect=RuntimeError("Solr is down"))], ids=["not_in_solr", "solr_down"])
    def test_edition_seed_solr_cant_answer_for_has_no_availability(self, monkeypatch, edition_access):
        edition = {"key": "/books/OL2M", "ocaid": "editionscan"}
        monkeypatch.setattr(legacy_lists, "get_solr_works", Mock(return_value={}))
        monkeypatch.setattr(legacy_lists, "get_solr_edition_access", edition_access)

        [item] = legacy_lists._resolve_list_view_items([_make_seed("/books/OL2M", "edition", document=edition)])

        assert item.doc == edition
        assert item.availability is None

    def test_orphan_seed_falls_back_to_document_without_crashing(self, monkeypatch):
        monkeypatch.setattr(legacy_lists, "get_solr_works", Mock(return_value={}))

        [item] = legacy_lists._resolve_list_view_items([_make_seed("/works/OL3W", "work", document=None)])

        assert item.doc is None
        assert item.availability is None

    def test_non_book_seed_has_no_doc_or_availability(self, monkeypatch):
        monkeypatch.setattr(legacy_lists, "get_solr_works", Mock(return_value={}))
        edition_access_mock = Mock()
        monkeypatch.setattr(legacy_lists, "get_solr_edition_access", edition_access_mock)

        [item] = legacy_lists._resolve_list_view_items([_make_seed("subject:foo", "subject")])

        assert item.doc is None
        assert item.availability is None
        edition_access_mock.assert_not_called()


class TestListViewGet:
    """Tests for the list_view HTML handler."""

    def test_non_html_encoding_returns_406(self, monkeypatch):
        monkeypatch.setattr(web.ctx, "encoding", "json", raising=False)

        with pytest.raises(web.HTTPError):
            legacy_lists.list_view().GET("/lists/OL1L")

    def test_missing_list_raises_notfound(self, monkeypatch):
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None))
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)

        mock_site = Mock()
        mock_site.get.return_value = None
        with patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context:
            mock_site_context.get.return_value = mock_site

            with pytest.raises(web.HTTPError):
                legacy_lists.list_view().GET("/lists/OL999L")

    def test_deleted_list_renders_delete_template_with_404(self, monkeypatch):
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None))

        deleted = SimpleNamespace(type=SimpleNamespace(key="/type/delete"))
        mock_site = Mock()
        mock_site.get.return_value = deleted

        render_mock = Mock(return_value="rendered")
        with (
            patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context,
            patch("openlibrary.plugins.openlibrary.lists.render_template", render_mock),
        ):
            mock_site_context.get.return_value = mock_site

            result = legacy_lists.list_view().GET("/lists/OL1L")

        assert result == "rendered"
        render_mock.assert_called_once_with("type/delete/view", deleted)

    def test_only_current_page_seeds_are_resolved(self, monkeypatch):
        """Batch resolution must only ever see the seeds on the requested page."""
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None, page="2", sort=None))

        all_seeds = [_make_seed(f"/works/OL{i}W", "work") for i in range(120)]
        lst = SimpleNamespace(
            type=SimpleNamespace(key="/type/list"),
            get_seeds=Mock(return_value=all_seeds),
        )
        mock_site = Mock()
        mock_site.get.return_value = lst

        resolve_mock = Mock(return_value=[])
        render_mock = Mock(return_value="rendered")
        with (
            patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context,
            patch("openlibrary.plugins.openlibrary.lists._resolve_list_view_items", resolve_mock),
            patch("openlibrary.plugins.openlibrary.lists.render_template", render_mock),
        ):
            mock_site_context.get.return_value = mock_site

            legacy_lists.list_view().GET("/lists/OL1L")

        # page=2 (1-indexed in the query string) -> zero-indexed page 1 ->
        # seeds[50:100], i.e. exactly LIST_VIEW_PAGE_SIZE items, never the full list.
        resolve_mock.assert_called_once_with(all_seeds[50:100])
        render_mock.assert_called_once_with("type/list/view", lst, [], 1, 50, None)

    @pytest.mark.parametrize(
        ("sort", "expected_keys"),
        [
            ("added", [f"/works/OL{i}W" for i in range(19, -1, -1)]),
            ("title", [f"/works/OL{i}W" for i in range(15, 35)]),
            ("last_modified", [f"/works/OL{i}W" for i in range(54, 34, -1)]),
        ],
    )
    def test_sort_is_applied_before_pagination(self, monkeypatch, sort, expected_keys):
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None, page="2", sort=sort))
        # Rotated values, so each sort's second page differs from the unsorted slice and the reversed one.
        all_seeds = [SimpleNamespace(key=f"/works/OL{i}W", type="work", title=f"Book {(i + 35) % 70:02d}", last_update=(i + 35) % 70) for i in range(70)]
        lst = SimpleNamespace(
            type=SimpleNamespace(key="/type/list"),
            get_seeds=Mock(return_value=all_seeds),
        )
        mock_site = Mock()
        mock_site.get.return_value = lst

        resolve_mock = Mock(return_value=[])
        with (
            patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context,
            patch(
                "openlibrary.plugins.openlibrary.lists._resolve_list_view_items",
                resolve_mock,
            ),
            patch(
                "openlibrary.plugins.openlibrary.lists.render_template",
                Mock(return_value="rendered"),
            ),
        ):
            mock_site_context.get.return_value = mock_site
            legacy_lists.list_view().GET("/lists/OL1L")

        resolved_keys = [seed.key for seed in resolve_mock.call_args.args[0]]
        assert resolved_keys == expected_keys
        lst.get_seeds.assert_called_once_with(resolve_redirects=True)

    @pytest.mark.parametrize("sort", ["added", "title", "last_modified"])
    def test_series_ignores_sort_and_keeps_volume_order(self, monkeypatch, sort):
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None, page=None, sort=sort))
        volumes = [
            SimpleNamespace(key="/works/OL1W", type="work", title="Zebra", last_update=1),
            SimpleNamespace(key="/works/OL2W", type="work", title="Apple", last_update=2),
        ]
        lst = SimpleNamespace(
            type=SimpleNamespace(key="/type/series"),
            get_seeds=Mock(return_value=volumes),
        )
        mock_site = Mock()
        mock_site.get.return_value = lst

        resolve_mock = Mock(return_value=[])
        render_mock = Mock(return_value="rendered")
        with (
            patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context,
            patch("openlibrary.plugins.openlibrary.lists._resolve_list_view_items", resolve_mock),
            patch("openlibrary.plugins.openlibrary.lists.render_template", render_mock),
        ):
            mock_site_context.get.return_value = mock_site
            legacy_lists.list_view().GET("/series/OL1L")

        resolve_mock.assert_called_once_with(volumes)
        # The template must not get the sort either, or it shows per-row "Edited" dates.
        render_mock.assert_called_once_with("type/list/view", lst, [], 0, 50, None)

    def test_page_zero_query_param_preserves_preexisting_slicing_quirk(self, monkeypatch):
        """`?page=0` -> page=-1 -> a negative-start slice that yields no items.

        safeint(query_param('page'), 1) - 1 has no lower bound; the quirk is
        preserved intentionally rather than fixed as a silent side effect.
        """
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None, page="0", sort=None))

        all_seeds = [_make_seed(f"/works/OL{i}W", "work") for i in range(10)]
        lst = SimpleNamespace(
            type=SimpleNamespace(key="/type/list"),
            get_seeds=Mock(return_value=all_seeds),
        )
        mock_site = Mock()
        mock_site.get.return_value = lst

        resolve_mock = Mock(return_value=[])
        render_mock = Mock(return_value="rendered")
        with (
            patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context,
            patch("openlibrary.plugins.openlibrary.lists._resolve_list_view_items", resolve_mock),
            patch("openlibrary.plugins.openlibrary.lists.render_template", render_mock),
        ):
            mock_site_context.get.return_value = mock_site

            legacy_lists.list_view().GET("/lists/OL1L")

        # page=0 -> page=-1 -> seeds[-50:0], which Python clamps to an empty
        # slice here.
        resolve_mock.assert_called_once_with(all_seeds[-50:0])
        assert all_seeds[-50:0] == []

    def test_non_view_mode_is_delegated_to_mode_machinery(self, monkeypatch):
        """?m=history (and any other non-view mode) is handed back to the
        mode machinery, which the page registration would otherwise shadow."""
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None, m="history"))

        fake_mode = Mock()
        fake_mode.return_value.GET.return_value = "history page"
        monkeypatch.setattr(legacy_lists, "find_mode", lambda: (fake_mode, ["/lists/OL1L"]))

        result = legacy_lists.list_view().GET("/lists/OL1L")

        assert result == "history page"
        fake_mode.return_value.GET.assert_called_once_with("/lists/OL1L")

    def test_unknown_mode_redirects_to_default_view(self, monkeypatch):
        """An unregistered mode falls back the way delegate() does:
        seeother to m=None."""
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        monkeypatch.setattr(web.ctx, "path", "/lists/OL1L", raising=False)
        monkeypatch.setattr(web.ctx, "home", "", raising=False)
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)
        monkeypatch.setattr(web, "input", lambda **kw: web.storage(v=None, m="bogus"))
        monkeypatch.setattr(web, "changequery", lambda **kw: "/lists/OL1L")
        monkeypatch.setattr(legacy_lists, "find_mode", lambda: (None, None))

        with pytest.raises(web.HTTPError) as excinfo:
            legacy_lists.list_view().GET("/lists/OL1L")

        assert excinfo.value.args[0] == "303 See Other"
        assert any(h[0] == "Location" and h[1] == "/lists/OL1L" for h in web.ctx.headers)


class TestUserListsEviction:
    def test_get_user_lists_uses_the_cached_default_limit(self):
        user = Mock()
        user.get_lists.return_value = []
        with patch.object(legacy_lists, "get_current_user", return_value=user):
            assert legacy_lists.get_user_lists(None) == []
        user.get_lists.assert_called_once_with(sort=True)

    def test_process_new_list_evicts_the_users_memoised_lists(self):
        user = Mock(key="/people/alice")
        user.new_list.return_value = Mock(key="/people/alice/lists/OL1L", dict=Mock(return_value={}))
        site = Mock()
        with (
            patch.object(legacy_lists.spamcheck, "is_spam", return_value=False),
            patch.object(legacy_lists.cache.valkey_cache, "delete") as delete,
        ):
            legacy_lists.lists_json.process_new_list(user, {"name": "x", "seeds": []}, site)
        site.save.assert_called_once()
        delete.assert_called_once_with("d/people/alice")

    def test_process_delete_evicts_the_owners_memoised_lists(self):
        doc = Mock(key="/people/alice/lists/OL1L")
        fake_site = Mock()
        token = legacy_lists.site.set(fake_site)
        try:
            with patch.object(legacy_lists.cache.valkey_cache, "delete") as delete:
                legacy_lists.lists_delete.process_delete(doc, doc.key)
        finally:
            legacy_lists.site.reset(token)
        fake_site.save.assert_called_once()
        delete.assert_any_call("d/people/alice")

    def test_process_delete_evicts_the_showcase(self):
        doc = Mock(key="/people/alice/lists/OL1L")
        token = legacy_lists.site.set(Mock())
        try:
            with patch.object(legacy_lists.cache.valkey_cache, "delete") as delete:
                legacy_lists.lists_delete.process_delete(doc, doc.key)
        finally:
            legacy_lists.site.reset(token)
        delete.assert_any_call("core.patron_lists./people/alice/lists/OL1L")


class TestListCreationFormSignals:
    """Creating a list only logs the honeypot and timing; the list is saved either way and carries neither field."""

    @pytest.fixture
    def current(self, monkeypatch, caplog):
        user = Mock(key="/people/alice", created=datetime(2020, 1, 1))
        current = Mock(get_user=lambda: user)
        current.seq.next_value.return_value = 7
        token = request_site.set(current)
        monkeypatch.setattr(legacy_lists.spamcheck, "get_secret_key", lambda: "test-secret")
        monkeypatch.setattr(legacy_lists.spamcheck, "is_spam", lambda *a, **kw: False)
        monkeypatch.setattr(web.ctx, "env", {"CONTENT_TYPE": "application/x-www-form-urlencoded"}, raising=False)
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)
        monkeypatch.setattr(web.ctx, "home", "", raising=False)
        monkeypatch.setattr(web.ctx, "path", "/people/alice/lists/add", raising=False)
        caplog.set_level("INFO", logger="openlibrary.spam_signals")
        current.logged = lambda: [json.loads(r.getMessage().split(" ", 1)[1]) for r in caplog.records if r.getMessage().startswith("form_signals ")]
        yield current
        request_site.reset(token)

    @staticmethod
    def post_form(monkeypatch, **fields):
        form = {"name": "Favorites", "description": "", "seeds--0--thing--key": "/works/OL1W"} | fields
        monkeypatch.setattr(web, "data", lambda: urlencode(form).encode())
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults, **form))
        with pytest.raises(web.HTTPError, match="303 See Other"):
            raise legacy_lists.lists_add().POST("/people/alice", "lists")

    @pytest.mark.parametrize(
        ("signal_fields", "timing", "honeypot_filled"),
        [
            pytest.param(lambda token: {"ol_extra_notes": "", "ol_form_token": token(60)}, "ok", False, id="normal"),
            pytest.param(lambda token: {"ol_extra_notes": "cheap pills", "ol_form_token": token(60)}, "ok", True, id="honeypot-filled"),
            pytest.param(lambda token: {"ol_extra_notes": "", "ol_form_token": token(1)}, "fast", False, id="fast"),
            pytest.param(lambda token: {}, "missing", False, id="missing-token"),
            pytest.param(lambda token: {"ol_form_token": "list|1.000|forged"}, "invalid", False, id="forged-token"),
        ],
    )
    def test_html_form(self, current, monkeypatch, signal_fields, timing, honeypot_filled):
        def token(seconds_ago):
            now = time.time()
            monkeypatch.setattr(legacy_lists.spamcheck.time, "time", lambda: now - seconds_ago)
            try:
                return legacy_lists.spamcheck.make_form_token("list")
            finally:
                monkeypatch.setattr(legacy_lists.spamcheck.time, "time", lambda: now)

        self.post_form(monkeypatch, **signal_fields(token))

        (saved,) = current.save_many.call_args.args
        assert saved == [
            {"key": "/people/alice/lists/OL7L", "type": {"key": "/type/list"}, "name": "Favorites", "description": "", "seeds": [{"key": "/works/OL1W"}]}
        ]
        (logged,) = current.logged()
        assert (logged["surface"], logged["username"], logged["timing"], logged["honeypot_filled"]) == ("list", "alice", timing, honeypot_filled)

    def test_html_form_survives_a_failure_to_record(self, current, monkeypatch):
        monkeypatch.setattr(legacy_lists.spamcheck, "_log_submission", Mock(side_effect=RuntimeError("boom")))
        self.post_form(monkeypatch, ol_extra_notes="x")
        current.save_many.assert_called_once()

    def test_editing_a_list_records_nothing(self, current, monkeypatch):
        form = {"key": "/people/alice/lists/OL7L", "name": "Favorites", "description": ""}
        monkeypatch.setattr(web, "data", lambda: urlencode(form).encode())
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults, **form))
        with pytest.raises(web.HTTPError, match="303 See Other"):
            raise legacy_lists.lists_edit().POST("/people/alice", "lists", "OL7L")
        assert current.logged() == []

    @pytest.mark.parametrize("recording_fails", [False, True])
    def test_json_api_is_counted_as_formless(self, current, monkeypatch, recording_fails):
        if recording_fails:
            monkeypatch.setattr(legacy_lists.spamcheck, "_log_submission", Mock(side_effect=RuntimeError("boom")))
        user = Mock(key="/people/alice")
        user.new_list.return_value = Mock(key="/people/alice/lists/OL1L", dict=Mock(return_value={"name": "x"}))
        with patch.object(legacy_lists.cache.memcache_cache, "delete"):
            legacy_lists.lists_json.process_new_list(user, {"name": "x", "seeds": []}, current)

        assert current.save.call_args.args == ({"name": "x"},)
        if not recording_fails:
            (logged,) = current.logged()
            assert (logged["surface"], logged["timing"], logged["honeypot_filled"]) == ("list-json", "no-form", False)


class TestConvertList:
    def test_convert_list_uses_contextvar_site(self, monkeypatch):
        """convert_list should load data via the request-scoped site ContextVar,
        not web.ctx.site (which is a startup singleton under FastAPI with a stale cache).
        """
        fake_site = Mock()
        fake_site._load.return_value = {
            "key": "/people/alice/lists/OL1L",
            "name": "Fresh List",
            "seeds": [],
        }
        stale_web_ctx_site = Mock()
        stale_web_ctx_site._load.return_value = {
            "key": "/people/alice/lists/OL1L",
            "name": "Stale List",
            "seeds": [],
        }
        monkeypatch.setattr(web.ctx, "site", stale_web_ctx_site, raising=False)

        token = legacy_lists.site.set(fake_site)
        try:
            lst = legacy_lists.convert_list("/people/alice/lists/OL1L")
            assert lst._site is fake_site
            assert lst.name == "Fresh List"
            fake_site._load.assert_called_once_with("/people/alice/lists/OL1L")
            stale_web_ctx_site._load.assert_not_called()
        finally:
            legacy_lists.site.reset(token)


class TestListsAddGet:
    @pytest.mark.parametrize(
        ("user_key", "list_type_plural", "community"),
        [
            (None, "lists", True),
            ("/people/alice", "lists", False),
            (None, "series", False),
        ],
    )
    def test_marks_only_the_community_list_form(self, user_key, list_type_plural, community):
        render_mock = Mock(return_value="rendered")
        with (
            patch("openlibrary.plugins.openlibrary.lists.site") as mock_site_context,
            patch("openlibrary.plugins.openlibrary.lists.render_template", render_mock),
            patch.object(ListRecord, "from_input", return_value="record"),
        ):
            mock_site_context.get.return_value.can_write.return_value = True
            legacy_lists.lists_add().GET(user_key, list_type_plural)

        assert render_mock.call_args.kwargs["community"] is community
