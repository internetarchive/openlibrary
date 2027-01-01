import datetime as dt
from unittest.mock import MagicMock, Mock, PropertyMock, patch

import httpx2
import pytest
import web

from openlibrary.core import models
from openlibrary.mocks import mock_infobase
from openlibrary.utils.request_context import Visitor, visitor
from openlibrary.utils.request_context import site as site_var


class _FakeGroup:
    def __init__(self, key: str):
        self.key = key


class TestUserGroupMembership:
    @pytest.mark.parametrize(
        ("group_keys", "check_groups", "expected"),
        [
            ([], ["/usergroup/librarians"], False),
            ([], ["/usergroup/librarians", "/usergroup/admin"], False),
            (["/usergroup/librarians"], ["/usergroup/librarians"], True),
            (["/usergroup/librarians"], ["/usergroup/admin"], False),
            (["/usergroup/librarians", "/usergroup/admin"], ["/usergroup/librarians"], True),
            (["/usergroup/admin"], ["/usergroup/librarians", "/usergroup/admin"], True),
            (["/usergroup/admin"], ["/usergroup/librarians", "/usergroup/super-librarians"], False),
            ([], [], False),
        ],
    )
    def test_is_member_of_any(self, monkeypatch, group_keys, check_groups, expected):
        groups = [_FakeGroup(k) for k in group_keys]
        user = models.User(MockSite(), "/people/test", data={})
        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=groups),
        )
        assert user.is_member_of_any(check_groups) == expected

    @pytest.mark.parametrize(
        ("group_keys", "check_group", "expected"),
        [
            ([], "librarians", False),
            ([], "/usergroup/librarians", False),
            (["/usergroup/librarians"], "librarians", True),
            (["/usergroup/librarians"], "/usergroup/librarians", True),
            (["/usergroup/librarians"], "admin", False),
            (["/usergroup/librarians"], "/usergroup/admin", False),
            (["/usergroup/admin"], "librarians", False),
            (["/usergroup/super-librarians"], "super-librarians", True),
        ],
    )
    def test_is_usergroup_member(self, monkeypatch, group_keys, check_group, expected):
        groups = [_FakeGroup(k) for k in group_keys]
        user = models.User(MockSite(), "/people/test", data={})
        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=groups),
        )
        assert user.is_usergroup_member(check_group) == expected

    def test_is_librarian_or_higher(self, monkeypatch):
        user = models.User(MockSite(), "/people/test", data={})

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[_FakeGroup("/usergroup/librarians")]),
        )
        assert user.is_librarian_or_higher() is True

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[_FakeGroup("/usergroup/admin")]),
        )
        assert user.is_librarian_or_higher() is True

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[_FakeGroup("/usergroup/super-librarians")]),
        )
        assert user.is_librarian_or_higher() is True

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[]),
        )
        assert user.is_librarian_or_higher() is False

    def test_is_librarian_or_higher_marks_the_visitor(self, monkeypatch):
        monkeypatch.setattr(models.User, "usergroups", PropertyMock(return_value=[_FakeGroup("/usergroup/librarians")]))
        token = visitor.set(me := Visitor(user_key="/people/test"))
        try:
            models.User(MockSite(), "/people/someone-else", data={}).is_librarian_or_higher()
            assert me.is_librarian is False
            models.User(MockSite(), "/people/test", data={}).is_librarian_or_higher()
            assert me.is_librarian is True
        finally:
            visitor.reset(token)

    def test_is_super_librarian_or_higher(self, monkeypatch):
        user = models.User(MockSite(), "/people/test", data={})

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[_FakeGroup("/usergroup/super-librarians")]),
        )
        assert user.is_super_librarian_or_higher() is True

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[_FakeGroup("/usergroup/admin")]),
        )
        assert user.is_super_librarian_or_higher() is True

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[_FakeGroup("/usergroup/librarians")]),
        )
        assert user.is_super_librarian_or_higher() is False

        monkeypatch.setattr(
            models.User,
            "usergroups",
            PropertyMock(return_value=[]),
        )
        assert user.is_super_librarian_or_higher() is False


class TestUserIsPrintDisabled:
    """``User.is_printdisabled()`` must read the unified request context, not
    ``web.cookies()``: FastAPI has no ``web.ctx``, so reading the ``pd``
    cookie there always returned nothing and print-disabled patrons lost
    Special Access on FastAPI-rendered carousels and partials.
    """

    def test_true_from_request_context(self, request_context_fixture, monkeypatch):
        # Simulate FastAPI: no web.py request exists, so web.cookies() raises.
        monkeypatch.setattr(web, "cookies", Mock(side_effect=RuntimeError("no web.py request")))
        request_context_fixture(print_disabled=True)
        user = models.User(MockSite(), "/people/test", data={})
        assert user.is_printdisabled() is True

    def test_false_from_request_context(self, request_context_fixture, monkeypatch):
        monkeypatch.setattr(web, "cookies", Mock(side_effect=RuntimeError("no web.py request")))
        user = models.User(MockSite(), "/people/test", data={})
        assert user.is_printdisabled() is False


class MockSite:
    def get(self, key):
        return models.Thing(self, key, data={})

    def _get_backreferences(self, thing):
        return {}


class MockLendableEdition(models.Edition):
    def get_ia_collections(self):
        return ["inlibrary"]


class MockPrivateEdition(models.Edition):
    def get_ia_collections(self):
        return ["inlibrary", "georgetown-university-law-library-rr"]


class TestEdition:
    def mock_edition(self, edition_class):
        data = {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "foo"}
        return edition_class(MockSite(), "/books/OL1M", data=data)

    def test_url(self):
        e = self.mock_edition(models.Edition)
        assert e.url() == "/books/OL1M/foo"
        assert e.url(v=1) == "/books/OL1M/foo?v=1"
        assert e.url(suffix="/add-cover") == "/books/OL1M/foo/add-cover"

        data = {
            "key": "/books/OL1M",
            "type": {"key": "/type/edition"},
        }
        e = models.Edition(MockSite(), "/books/OL1M", data=data)
        assert e.url() == "/books/OL1M/untitled"

    def test_get_ebook_info(self):
        e = self.mock_edition(models.Edition)
        assert e.get_ebook_info() == {}

    def test_is_not_in_private_collection(self):
        e = self.mock_edition(MockLendableEdition)
        assert not e.is_in_private_collection()

    def test_in_borrowable_collection_cuz_not_in_private_collection(self):
        e = self.mock_edition(MockLendableEdition)
        assert e.in_borrowable_collection()

    def test_is_in_private_collection(self):
        e = self.mock_edition(MockPrivateEdition)
        assert e.is_in_private_collection()

    def test_not_in_borrowable_collection_cuz_in_private_collection(self):
        e = self.mock_edition(MockPrivateEdition)
        assert not e.in_borrowable_collection()

    @pytest.mark.parametrize(
        ("isbn_or_asin", "expected"),
        [
            ("1111111111", ("1111111111", "")),  # ISBN 10
            ("9780747532699", ("9780747532699", "")),  # ISBN 13
            ("B06XYHVXVJ", ("", "B06XYHVXVJ")),  # ASIN
            ("b06xyhvxvj", ("", "B06XYHVXVJ")),  # Lower case ASIN
            ("", ("", "")),  # Nothing at all.
        ],
    )
    def test_get_isbn_or_asin(self, isbn_or_asin, expected) -> None:
        e: models.Edition = self.mock_edition(MockPrivateEdition)
        got = e.get_isbn_or_asin(isbn_or_asin)
        assert got == expected

    @pytest.mark.parametrize(
        ("isbn", "asin", "expected"),
        [
            ("1111111111", "", True),  # ISBN 10
            ("", "B06XYHVXVJ", True),  # ASIN
            ("9780747532699", "", True),  # ISBN 13
            ("0", "", False),  # Invalid ISBN length
            ("", "0", False),  # Invalid ASIN length
            ("", "", False),  # Nothing at all.
        ],
    )
    def test_is_valid_identifier(self, isbn, asin, expected) -> None:
        e: models.Edition = self.mock_edition(MockPrivateEdition)
        got = e.is_valid_identifier(isbn=isbn, asin=asin)
        assert got == expected

    @pytest.mark.parametrize(
        ("isbn", "asin", "expected"),
        [
            ("1111111111", "", ["1111111111", "9781111111113"]),
            ("9780747532699", "", ["0747532699", "9780747532699"]),
            ("", "B06XYHVXVJ", ["B06XYHVXVJ"]),
            (
                "9780747532699",
                "B06XYHVXVJ",
                ["0747532699", "9780747532699", "B06XYHVXVJ"],
            ),
            ("", "", []),
        ],
    )
    def test_get_identifier_forms(self, isbn: str, asin: str, expected: list[str]) -> None:
        e: models.Edition = self.mock_edition(MockPrivateEdition)
        got = e.get_identifier_forms(isbn=isbn, asin=asin)
        assert got == expected


class TestAuthor:
    def test_url(self):
        data = {"key": "/authors/OL1A", "type": {"key": "/type/author"}, "name": "foo"}

        e = models.Author(MockSite(), "/authors/OL1A", data=data)

        assert e.url() == "/authors/OL1A/foo"
        assert e.url(v=1) == "/authors/OL1A/foo?v=1"
        assert e.url(suffix="/add-photo") == "/authors/OL1A/foo/add-photo"

        data = {
            "key": "/authors/OL1A",
            "type": {"key": "/type/author"},
        }
        e = models.Author(MockSite(), "/authors/OL1A", data=data)
        assert e.url() == "/authors/OL1A/unnamed"


class TestSubject:
    def test_url(self):
        subject = models.Subject({"key": "/subjects/love"})
        assert subject.url() == "/subjects/love"
        assert subject.url("/lists") == "/subjects/love/lists"


class TestWork:
    def test_resolve_redirect_chain(self, monkeypatch):
        # e.g. https://openlibrary.org/works/OL2163721W.json

        # Chain:
        type_redir = {"key": "/type/redirect"}
        type_work = {"key": "/type/work"}
        work1_key = "/works/OL123W"
        work2_key = "/works/OL234W"
        work3_key = "/works/OL345W"
        work4_key = "/works/OL456W"
        work1 = {"key": work1_key, "location": work2_key, "type": type_redir}
        work2 = {"key": work2_key, "location": work3_key, "type": type_redir}
        work3 = {"key": work3_key, "location": work4_key, "type": type_redir}
        work4 = {"key": work4_key, "type": type_work}

        mock_site = mock_infobase.MockSite()
        mock_site.save(web.storage(work1))
        mock_site.save(web.storage(work2))
        mock_site.save(web.storage(work3))
        mock_site.save(web.storage(work4))
        monkeypatch.setattr(web.ctx, "site", mock_site, raising=False)
        token = site_var.set(mock_site)

        try:
            work_key = "/works/OL123W"
            redirect_chain = models.Work.get_redirect_chain(work_key)
            assert redirect_chain
            resolved_work = redirect_chain[-1]
            assert str(resolved_work.type) == type_work["key"], f"{resolved_work} of type {resolved_work.type} should be {type_work['key']}"
            assert resolved_work.key == work4_key, f"Should be work4.key: {resolved_work}"
        finally:
            site_var.reset(token)


class TestLoggedBooksDataLoadRatings:
    def test_load_ratings_batches_and_keeps_doc_order(self):
        docs = [web.storage(key=key) for key in ("/works/OL3W", "/works/OL1W", "/works/OL2W")]
        data = models.LoggedBooksData(username="alice", page_size=25, total_results=3, shelf_totals={}, docs=docs)

        with patch.object(models.Ratings, "get_users_ratings_of_works_sync", return_value={1: 5, 3: 2}) as get_ratings:
            data.load_ratings()

        get_ratings.assert_called_once_with("alice", [3, 1, 2])
        assert data.ratings == [2, 5, 0]


class TestImageInfo:
    @pytest.fixture
    def get(self, monkeypatch):
        get = MagicMock()
        monkeypatch.setattr(models.httpx2, "get", get)
        monkeypatch.setattr(models, "get_coverstore_url", lambda: "https://covers.openlibrary.org")
        return get

    def test_returns_metadata(self, get):
        get.return_value = httpx2.Response(
            200,
            json={"created": "2024-01-02T03:04:05", "author": "/people/ada", "width": 600, "height": 900},
            request=httpx2.Request("GET", "https://covers.openlibrary.org/b/id/123.json"),
        )
        site = MagicMock()
        info = models.Image(site, "b", 123).info(timeout=3)

        assert info["created"] == dt.datetime(2024, 1, 2, 3, 4, 5)
        assert info["author"] == site.get.return_value
        get.assert_called_once_with("https://covers.openlibrary.org/b/id/123.json", timeout=3, follow_redirects=True)

    def test_missing_cover_returns_none(self, get):
        get.return_value = httpx2.Response(404)
        assert models.Image(MagicMock(), "b", 123).info() is None

    @pytest.mark.parametrize("error", [httpx2.ReadTimeout("timed out"), httpx2.ConnectError("refused")])
    def test_failures_return_none_unless_strict(self, get, error):
        get.side_effect = error
        img = models.Image(MagicMock(), "b", 123)

        assert img.info() is None
        with pytest.raises(type(error)):
            img.info(strict=True)

    def test_invalid_json_body_returns_none_unless_strict(self, get):
        get.return_value = httpx2.Response(
            200,
            content=b"not json",
            request=httpx2.Request("GET", "https://covers.openlibrary.org/b/id/123.json"),
        )
        img = models.Image(MagicMock(), "b", 123)

        assert img.info() is None
        with pytest.raises(ValueError, match="Expecting value"):
            img.info(strict=True)

    @pytest.mark.parametrize("strict", [False, True])
    def test_unrelated_value_error_from_request_propagates(self, get, strict):
        get.side_effect = ValueError("unexpected")

        with pytest.raises(ValueError, match="unexpected"):
            models.Image(MagicMock(), "b", 123).info(strict=strict)

    @pytest.mark.parametrize("strict", [False, True])
    def test_invalid_metadata_propagates_value_error(self, get, strict):
        get.return_value = httpx2.Response(
            200,
            json={"created": "not a date", "author": None},
            request=httpx2.Request("GET", "https://covers.openlibrary.org/b/id/123.json"),
        )

        with pytest.raises(ValueError, match="invalid literal for int"):
            models.Image(MagicMock(), "b", 123).info(strict=strict)


class TestDataEntryExpiry:
    """The ("d" + key, sub) memoize sites share one cache entry, so each must write it with the same expiry."""

    @pytest.fixture
    def cache_set(self, monkeypatch):
        fake = Mock()
        fake.get.return_value = None
        monkeypatch.setattr(models.cache, "shared_cache", lambda: fake)
        return fake.set

    @pytest.fixture
    def thing(self):
        return Mock(key="/works/OL1W", revision=10, _get_versions=Mock(return_value=[]), _get_lists_uncached=Mock(return_value=[]))

    @pytest.mark.parametrize(
        "method",
        [
            pytest.param(models.Thing._get_history_preview, id="thing-history"),
            pytest.param(models.Thing._get_lists_cached, id="thing-lists"),
            pytest.param(models.Work.__dict__["edition_count"].func, id="work-edition-count"),
            pytest.param(models.User._get_lists_cached, id="user-lists"),
        ],
    )
    def test_site_writes_shared_expiry(self, cache_set, thing, method):
        thing._site._request.return_value = 3
        method(thing)
        cache_set.assert_called_once()
        assert cache_set.call_args.args[0] == "d/works/OL1W"
        assert cache_set.call_args.kwargs["expires"] == models.DATA_ENTRY_EXPIRES == 3600


class TestGetListsUncached:
    """Infobase returns one key per index row, and a list can have a leftover duplicate row (#8998)."""

    RETRO_MAC = "/people/alice/lists/OL1L"
    DESIGN = "/people/bob/lists/OL2L"

    @pytest.fixture
    def edition(self):
        index_rows = [self.RETRO_MAC, self.RETRO_MAC, self.DESIGN]

        def things(query):
            offset = query.get("offset", 0)
            return index_rows[offset : offset + query["limit"]]

        return models.Edition(Mock(things=things), "/books/OL1M", data={})

    def test_returns_each_list_once(self, edition):
        assert edition._get_lists_uncached(limit=50, offset=0) == [self.RETRO_MAC, self.DESIGN]

    def test_pages_over_unique_lists(self, edition):
        pages = [edition._get_lists_uncached(limit=1, offset=offset) for offset in range(3)]
        assert pages == [[self.RETRO_MAC], [self.DESIGN], []]
