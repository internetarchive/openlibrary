"""Tests for the shared /borrow logic and the remaining borrow status handlers."""

import time
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
import web
from markupsafe import Markup

from openlibrary.book_providers import Acquisition, AcquisitionAccessLiteral
from openlibrary.core import cache
from openlibrary.core.jinja import render_jinja_template
from openlibrary.plugins.upstream import borrow


def _mock_edition(**attrs):
    edition = MagicMock()
    for name, value in attrs.items():
        setattr(edition, name, value)
    return edition


def _loan_api_response(**kwargs) -> httpx2.Response:
    """A 200 from the loan API. Without a body that says ``success``, the handler looks the loan up to confirm it."""
    return httpx2.Response(200, request=httpx2.Request("POST", "https://archive.org/services/loans/loan/"), **(kwargs or {"json": {}}))


# The actions that change state (return a loan, join/leave a waiting list) and
# so must never run on a GET (GHSA-f6c7-fpxc-7r63).
MUTATING_ACTIONS = ["return", "join-waitinglist", "leave-waitinglist"]


class TestMutatingActionsArePostOnly:
    """CSRF regression for GHSA-f6c7-fpxc-7r63.

    The borrow endpoint ran its state-changing actions on GET as well as POST.
    Auth cookies are ``SameSite=Lax``, so a browser attaches them to a top-level
    cross-site navigation (a link or a redirect) -- which means a forged GET
    could return a patron's loan or drop their (unrecoverable) waiting-list spot.
    The fix: the mutating actions reach ``s3_loan_api_async`` only when the
    request is a POST; a GET is inert and bounces to the edition page, mirroring
    the ``BatchImportApprove`` fix for GHSA-wq89-ph2h-pp44.

    Written to FAIL against the unfixed source, where ``handle_borrow_async``
    has no notion of the HTTP method, so a GET performs the state change exactly
    as a POST does (and the ``is_post`` argument does not yet exist).
    """

    async def _handle(self, action, *, is_post):
        """Drive handle_borrow_async() for a logged-in patron who holds a loan,
        with every external collaborator mocked, and return (result, s3_loan_api)."""
        user = MagicMock(key="/people/reader")
        user.has_borrowed_async = AsyncMock(return_value=False)
        account = MagicMock(itemname="ia_item")
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M")
        edition.url.return_value = "/books/OL1M/Some_Title"
        edition.title = "Some Title"

        with ExitStack() as stack:
            p = stack.enter_context
            mock_site = p(patch("openlibrary.plugins.upstream.borrow.site"))
            mock_site.get.return_value.get.return_value = edition
            p(patch("openlibrary.book_providers.get_book_provider", return_value=None))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_availability_async", return_value={}))
            p(patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=user))
            p(patch("openlibrary.plugins.upstream.borrow.OpenLibraryAccount.get_by_email", return_value=account))
            p(patch("openlibrary.plugins.upstream.borrow.parse_s3_cookie", return_value={"s3_key": "x"}))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_cached_loans_of_user"))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_cached_user_waiting_loans"))
            p(patch("openlibrary.plugins.upstream.borrow.home_member"))
            p(patch("openlibrary.plugins.upstream.borrow.app_metrics"))
            s3_loan_api = p(patch("openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async"))
            result = await borrow.handle_borrow_async(
                "/books/OL1M",
                borrow.BorrowParams(action=action),
                s3_cookie="s3-token",
                is_post=is_post,
            )
        return result, s3_loan_api

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", MUTATING_ACTIONS)
    async def test_get_does_not_reach_the_loan_api(self, action):
        """The core CSRF fix: a GET must never call the loan/waitlist API."""
        _result, s3_loan_api = await self._handle(action, is_post=False)
        s3_loan_api.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", MUTATING_ACTIONS)
    async def test_get_bounces_to_the_edition_page(self, action):
        result, _s3_loan_api = await self._handle(action, is_post=False)
        assert result == borrow.BorrowRedirect("/books/OL1M/Some_Title")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", MUTATING_ACTIONS)
    async def test_post_still_reaches_the_loan_api(self, action):
        """The fix must not break the legitimate POST path."""
        _result, s3_loan_api = await self._handle(action, is_post=True)
        s3_loan_api.assert_called_once()


class TestBorrowInvalidatesPatronCaches:
    """The cached loans and waiting list are stored under the real memoize key, so the handler must delete exactly that key."""

    @pytest.mark.parametrize(
        ("action", "memoized_name"),
        [
            ("return", "get_cached_loans_of_user"),
            ("join-waitinglist", "get_cached_user_waiting_loans"),
            ("leave-waitinglist", "get_cached_user_waiting_loans"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_cached_entry_is_removed(self, action, memoized_name):
        user = MagicMock(key="/people/reader")
        user.has_borrowed_async = AsyncMock(return_value=False)
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M", title="Some Title")
        edition.url.return_value = "/books/OL1M/Some_Title"
        memoized = cache.background_memoize(lambda user_key: [], key_prefix=f"test.{memoized_name}")
        memoized.cache_set((user.key,), {}, ["stale"], 0)
        assert memoized.cache_get((user.key,), {}) is not None

        with ExitStack() as stack:
            p = stack.enter_context
            mock_site = p(patch("openlibrary.plugins.upstream.borrow.site"))
            mock_site.get.return_value.get.return_value = edition
            p(patch("openlibrary.book_providers.get_book_provider", return_value=None))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_availability_async", return_value={}))
            p(patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=user))
            p(patch("openlibrary.plugins.upstream.borrow.OpenLibraryAccount.get_by_email", return_value=MagicMock(itemname="ia_item")))
            p(patch("openlibrary.plugins.upstream.borrow.parse_s3_cookie", return_value={"s3_key": "x"}))
            p(patch(f"openlibrary.plugins.upstream.borrow.lending.{memoized_name}", memoized))
            p(patch("openlibrary.plugins.upstream.borrow.home_member"))
            p(patch("openlibrary.plugins.upstream.borrow.app_metrics"))
            p(patch("openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async"))
            await borrow.handle_borrow_async("/books/OL1M", borrow.BorrowParams(action=action), s3_cookie="s3-token", is_post=True)

        assert memoized.cache_get((user.key,), {}) is None


class TestBorrowPostCore:
    @pytest.mark.asyncio
    async def test_not_found(self):
        with patch("openlibrary.plugins.upstream.borrow.site") as mock_site:
            mock_site.get.return_value.get.return_value = None
            result = await borrow.handle_borrow_async("/books/OL1M", borrow.BorrowParams(), s3_cookie=None)

        assert result == borrow.BorrowNotFound()

    @pytest.mark.asyncio
    async def test_locate_action_redirects_to_worldcat(self):
        edition = _mock_edition()
        edition.get_worldcat_url.return_value = "https://search.worldcat.org/title/1"

        with patch("openlibrary.plugins.upstream.borrow.site") as mock_site:
            mock_site.get.return_value.get.return_value = edition
            result = await borrow.handle_borrow_async("/books/OL1M", borrow.BorrowParams(action="locate"), s3_cookie=None)

        assert result == borrow.BorrowRedirect("https://search.worldcat.org/title/1")

    @pytest.mark.asyncio
    async def test_not_logged_in_redirects_to_login_and_clears_login_cookie(self):
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M")
        edition.url.return_value = "/books/OL1M/Some_Title"

        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=None),
            patch("openlibrary.plugins.upstream.borrow.lending.get_availability_async", return_value={}),
            patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=None),
        ):
            mock_site.get.return_value.get.return_value = edition
            result = await borrow.handle_borrow_async("/books/OL1M", borrow.BorrowParams(), s3_cookie=None)

        assert isinstance(result, borrow.BorrowRedirect)
        assert result.clear_login_cookie is True
        assert result.url.startswith("/account/login?redirect=")
        assert "action%3Dborrow" in result.url

    @pytest.mark.asyncio
    async def test_lending_limit_hit_returns_flash_and_redirect_to_key(self):
        # A real key: the borrow clears this reader's cached home page section, keyed by username.
        user = MagicMock(key="/people/reader")
        user.has_borrowed_async = AsyncMock(return_value=False)
        account = MagicMock(itemname="ia_item")
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M")
        edition.url.return_value = "/books/OL1M/Some_Title"

        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=None),
            patch("openlibrary.plugins.upstream.borrow.lending.get_availability_async", return_value={}),
            patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=user),
            patch("openlibrary.plugins.upstream.borrow.OpenLibraryAccount.get_by_email", return_value=account),
            patch("openlibrary.plugins.upstream.borrow.parse_s3_cookie", return_value={"s3_key": "x"}),
            patch("openlibrary.plugins.upstream.borrow.lending.get_loans_of_user_async", return_value=[]),
            patch("openlibrary.plugins.upstream.borrow.user_can_borrow_edition_async", return_value="borrow"),
            patch(
                "openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async",
                side_effect=borrow.lending.PatronAccessException,
            ),
        ):
            mock_site.get.return_value.get.return_value = edition
            result = await borrow.handle_borrow_async("/books/OL1M", borrow.BorrowParams(), s3_cookie=None)

        assert isinstance(result, borrow.BorrowRedirect)
        assert result.url == "/books/OL1M"
        assert result.flash is not None
        assert result.flash[0] == "error"

    @pytest.mark.asyncio
    async def test_an_unconfirmed_borrow_awaits_the_loan_lookup_and_redirects_to_the_reader(self):
        user = MagicMock(key="/people/reader")
        user.has_borrowed_async = AsyncMock(return_value=False)
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M")
        edition.url.return_value = "/books/OL1M/Some_Title"
        loans = [{"book": "/books/OL1M", "ocaid": "ocaid123", "_key": "loan-ocaid123"}]

        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=None),
            patch("openlibrary.plugins.upstream.borrow.lending.get_availability_async", return_value={}),
            patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=user),
            patch("openlibrary.plugins.upstream.borrow.OpenLibraryAccount.get_by_email", return_value=MagicMock(itemname="ia_item")),
            patch("openlibrary.plugins.upstream.borrow.parse_s3_cookie", return_value={"s3_key": "x"}),
            patch("openlibrary.plugins.upstream.borrow.lending.get_cached_loans_of_user"),
            patch("openlibrary.plugins.upstream.borrow.home_member"),
            patch("openlibrary.plugins.upstream.borrow.app_metrics") as app_metrics,
            patch("openlibrary.plugins.upstream.borrow.user_can_borrow_edition_async", return_value="borrow"),
            patch("openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async", return_value=_loan_api_response()),
            patch("openlibrary.plugins.upstream.borrow.lending.get_loans_of_user", side_effect=AssertionError("sync lookup used")),
            # No loan of this book before the borrow, and the new one after it.
            patch("openlibrary.plugins.upstream.borrow.lending.get_loans_of_user_async", side_effect=[[], loans]) as get_loans,
            patch("openlibrary.plugins.upstream.borrow.make_bookreader_auth_link", return_value="https://archive.org/reader") as auth_link,
        ):
            mock_site.get.return_value.get.return_value = edition
            result = await borrow.handle_borrow_async("/books/OL1M", borrow.BorrowParams(), s3_cookie=None)

        assert result == borrow.BorrowRedirect("https://archive.org/reader")
        assert get_loans.await_args_list == [(("/people/reader",),)] * 2
        assert auth_link.call_args.args[0] == "loan-ocaid123"
        app_metrics.loan_request.assert_called_once_with("borrow", "started")


@pytest.mark.parametrize(
    ("bookreader_url", "expected"),
    [
        (None, "https://archive.org/bookreader/BookReaderAuth.php"),
        ("http://localhost:8025", "http://localhost:8025/bookreader/BookReaderAuth.php"),
    ],
)
def test_bookreader_auth_link_goes_to_the_configured_reader(monkeypatch, bookreader_url, expected):
    monkeypatch.setattr(borrow.config, "bookreader_url", bookreader_url, raising=False)
    monkeypatch.setattr(borrow.config, "ia_access_secret", "secret", raising=False)
    monkeypatch.setattr(borrow, "bookreader_host", "archive.org")

    link = borrow.make_bookreader_auth_link("loan-ocaid123", "ocaid123", "/stream/ocaid123", ia_userid="@reader")

    assert link.split("?")[0] == expected


class TestArchiveOrgFailures:
    """How the handler takes archive.org's answers. When a lending call fails, a patron reading a book
    is sent on to archive.org, and a patron changing a loan or waiting list gets a message."""

    ARCHIVE_URL = "https://archive.org/stream/ocaid123?ref=ol"

    async def _handle(self, action, *, get_loans=None, s3_loan_api=None, has_borrowed=None, cached_loans=None):
        user = MagicMock(key="/people/reader")
        user.has_borrowed_async = has_borrowed or AsyncMock(return_value=False)
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M", title="Some Title")
        edition.url.return_value = "/books/OL1M/Some_Title"

        with ExitStack() as stack:
            p = stack.enter_context
            mock_site = p(patch("openlibrary.plugins.upstream.borrow.site"))
            mock_site.get.return_value.get.return_value = edition
            p(patch("openlibrary.book_providers.get_book_provider", return_value=None))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_availability_async", return_value={}))
            p(patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=user))
            p(patch("openlibrary.plugins.upstream.borrow.OpenLibraryAccount.get_by_email", return_value=MagicMock(itemname="ia_item")))
            p(patch("openlibrary.plugins.upstream.borrow.parse_s3_cookie", return_value={"s3_key": "x"}))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_cached_loans_of_user", cached_loans or MagicMock()))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_cached_user_waiting_loans"))
            p(patch("openlibrary.plugins.upstream.borrow.home_member"))
            p(patch("openlibrary.plugins.upstream.borrow.app_metrics"))
            p(patch("openlibrary.plugins.upstream.borrow.user_can_borrow_edition_async", return_value="borrow"))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_loans_of_user_async", get_loans or AsyncMock(return_value=[])))
            p(patch("openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async", s3_loan_api or AsyncMock(return_value=_loan_api_response())))
            p(patch("openlibrary.plugins.upstream.borrow.make_bookreader_auth_link", return_value="https://archive.org/reader"))
            return await borrow.handle_borrow_async("/books/OL1M", borrow.BorrowParams(action=action), s3_cookie="s3-token", is_post=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["borrow", "browse", "read"])
    async def test_a_failed_loan_lookup_sends_a_reader_on_to_archive_org(self, action):
        result = await self._handle(action, get_loans=AsyncMock(side_effect=httpx2.ReadTimeout("timed out")))
        assert result == borrow.BorrowRedirect(self.ARCHIVE_URL)

    @pytest.mark.asyncio
    async def test_a_failed_borrow_call_sends_the_patron_on_to_archive_org(self):
        result = await self._handle("borrow", s3_loan_api=AsyncMock(side_effect=httpx2.ConnectError("refused")))
        assert result == borrow.BorrowRedirect(self.ARCHIVE_URL)

    @pytest.mark.asyncio
    async def test_a_loan_made_before_the_lookup_fails_still_reaches_the_book(self):
        """The borrow went through, so archive.org has the loan and opens the book."""
        result = await self._handle("borrow", get_loans=AsyncMock(side_effect=[[], httpx2.ReadTimeout("timed out")]))
        assert result == borrow.BorrowRedirect(self.ARCHIVE_URL)

    @pytest.mark.asyncio
    async def test_a_confirmed_loan_opens_the_reader_without_looking_it_up_again(self):
        get_loans = AsyncMock(return_value=[])
        s3_loan_api = AsyncMock(return_value=_loan_api_response(json={"success": True}))
        result = await self._handle("borrow", get_loans=get_loans, s3_loan_api=s3_loan_api)
        assert result == borrow.BorrowRedirect("https://archive.org/reader")
        get_loans.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [{"json": {}}, {"json": {"success": False}}, {"json": []}, {"text": "<html>"}])
    async def test_an_unconfirmed_loan_that_is_not_found_goes_to_archive_org(self, answer):
        get_loans = AsyncMock(return_value=[])
        result = await self._handle("borrow", get_loans=get_loans, s3_loan_api=AsyncMock(return_value=_loan_api_response(**answer)))
        assert result == borrow.BorrowRedirect(self.ARCHIVE_URL)
        assert get_loans.await_count == 2

    @pytest.mark.asyncio
    async def test_the_loans_cached_before_a_confirmed_loan_are_dropped(self):
        cached_loans = cache.background_memoize(lambda user_key: [], key_prefix="test.borrow_new_loan")

        async def get_loans(user_key):
            # As the real lookup does, before the loan is made.
            cached_loans.cache_set((user_key,), {}, [], time.time())
            return []

        s3_loan_api = AsyncMock(return_value=_loan_api_response(json={"success": True}))
        await self._handle("borrow", get_loans=get_loans, s3_loan_api=s3_loan_api, cached_loans=cached_loans)

        assert cached_loans.cache_get(("/people/reader",), {}) is None

    @pytest.mark.asyncio
    async def test_a_patron_already_holding_the_loan_is_looked_up_once(self):
        loans = [{"book": "/books/OL1M", "ocaid": "ocaid123", "_key": "loan-ocaid123"}]
        get_loans = AsyncMock(return_value=loans)
        s3_loan_api = AsyncMock()
        result = await self._handle("borrow", get_loans=get_loans, s3_loan_api=s3_loan_api)
        assert result == borrow.BorrowRedirect("https://archive.org/reader")
        get_loans.assert_awaited_once()
        s3_loan_api.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_loan_recorded_against_another_edition_of_the_scan_still_opens_the_reader(self):
        """Editions sharing an ocaid share the loan, but the loan's book key names only one of them."""
        loans = [{"book": "/books/OL2M", "ocaid": "ocaid123", "_key": "loan-ocaid123"}]
        s3_loan_api = AsyncMock()
        result = await self._handle("borrow", get_loans=AsyncMock(return_value=loans), s3_loan_api=s3_loan_api)
        assert result == borrow.BorrowRedirect("https://archive.org/reader")
        s3_loan_api.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("action", "recorded"), [("read", True), ("borrow", False)])
    async def test_only_reading_a_held_loan_is_recorded_in_the_read_history(self, action, recorded):
        loans = [{"book": "/books/OL1M", "ocaid": "ocaid123", "_key": "loan-ocaid123"}]
        with (
            patch("openlibrary.plugins.upstream.borrow.extract_numeric_id_from_olid", side_effect=["2", "1"]),
            patch("openlibrary.core.read_history.ReadHistory.add", AsyncMock()) as add,
        ):
            result = await self._handle(action, get_loans=AsyncMock(return_value=loans))
        assert result == borrow.BorrowRedirect("https://archive.org/reader")
        if recorded:
            add.assert_awaited_once_with(username="reader", work_id=2, edition_id=1)
        else:
            add.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", MUTATING_ACTIONS)
    async def test_a_failed_change_returns_to_the_page_with_a_message(self, action):
        result = await self._handle(action, s3_loan_api=AsyncMock(side_effect=httpx2.ReadTimeout("timed out")))
        assert result == borrow.BorrowRedirect("/books/OL1M/Some_Title", flash=("error", borrow.ia_unavailable_message()))

    @pytest.mark.asyncio
    async def test_a_return_that_cannot_be_confirmed_returns_to_the_page_with_a_message(self):
        result = await self._handle("return", has_borrowed=AsyncMock(side_effect=httpx2.ConnectError("refused")))
        assert result == borrow.BorrowRedirect("/books/OL1M/Some_Title", flash=("error", borrow.ia_unavailable_message()))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("action", "ia_action"), [("join-waitinglist", "join_waitlist"), ("leave-waitinglist", "leave_waitlist")])
    async def test_a_rejected_waiting_list_change_is_a_message_not_a_500(self, action, ia_action):
        s3_loan_api = AsyncMock(side_effect=borrow.lending.PatronAccessException)
        result = await self._handle(action, s3_loan_api=s3_loan_api)
        assert isinstance(result, borrow.BorrowRedirect)
        assert result.url == "/books/OL1M/Some_Title"
        assert result.flash is not None
        assert result.flash[0] == "error"
        assert s3_loan_api.await_args.kwargs["action"] == ia_action


class TestUserCanBorrowEdition:
    """The borrow route runs on FastAPI's event loop, so a blocking archive.org call
    here stalls every request on the worker, not just this one."""

    @pytest.fixture(autouse=True)
    def no_blocking_ia_calls(self, monkeypatch):
        monkeypatch.setattr(borrow.lending.ia_lending_api, "_post", MagicMock(side_effect=AssertionError("blocking archive.org call")))
        monkeypatch.setattr(borrow, "req_context", MagicMock(**{"get.return_value.print_disabled": False}))

    @staticmethod
    async def _can_borrow(lending_status: dict, *, loan_count: int = 0, waiting_loans=None):
        edition = _mock_edition(ocaid="ocaid123")
        with (
            patch("openlibrary.plugins.upstream.borrow.lending.get_groundtruth_availability_async", return_value=lending_status),
            patch.object(borrow.lending.ia_lending_api, "query_async", AsyncMock(return_value=waiting_loans)) as query,
        ):
            return await borrow.user_can_borrow_edition_async(edition, ia_itemname="ia_item", loan_count=loan_count), query

    @pytest.mark.asyncio
    async def test_a_patron_at_the_loan_limit_cannot_borrow(self):
        access, _query = await self._can_borrow({"is_lendable": True, "available_to_borrow": True}, loan_count=borrow.user_max_loans)
        assert access is False

    @pytest.mark.asyncio
    async def test_first_in_the_waiting_list_can_borrow(self):
        access, query = await self._can_borrow(
            {"is_lendable": True, "available_to_waitlist": True},
            waiting_loans=[{"status": "available", "position": 1}],
        )
        assert access == "borrow"
        query.assert_awaited_once_with(userid="ia_item", identifier="ocaid123")

    @pytest.mark.asyncio
    async def test_a_patron_still_waiting_cannot_borrow(self):
        access, _query = await self._can_borrow(
            {"is_lendable": True, "available_to_waitlist": True},
            waiting_loans=[{"status": "waiting", "position": 2}],
        )
        assert access is False

    @pytest.mark.asyncio
    async def test_a_patron_not_on_the_waiting_list_cannot_borrow(self):
        access, _query = await self._can_borrow({"is_lendable": True, "available_to_waitlist": True}, waiting_loans=None)
        assert access is False


class TestProviderBorrow:
    """A provider that lends its own copies (Lenny, #13686).

    `handle_borrow_async` forwarded only `open-access` acquisitions to their
    provider. A `borrow` one fell through to the Internet Archive branch, which
    has no identifier to work with on a non-IA edition -- so the patron reached
    a bare `archive.org/stream/` instead of the library holding the book.
    """

    @staticmethod
    def _lenny(access: AcquisitionAccessLiteral, url: str):
        provider = MagicMock()
        provider.short_name = "lenny"
        provider.get_acquisitions.return_value = [Acquisition(access=access, format="web", price=None, url=url, provider_name="lenny")]
        return provider

    BORROW_URL = "https://lennyforlibraries.org/v1/api/items/46539165/borrow"

    async def _handle(self, provider, action="borrow"):
        edition = _mock_edition(ocaid=None, key="/books/OL46539165M")
        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=provider),
            patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=None),
            patch("openlibrary.plugins.upstream.borrow.render_jinja_template") as mock_render,
        ):
            mock_site.get.return_value.get.return_value = edition
            await borrow.handle_borrow_async("/books/OL46539165M", borrow.BorrowParams(action=action), s3_cookie=None)
        return mock_render

    @pytest.mark.asyncio
    async def test_a_borrow_acquisition_is_forwarded_to_the_provider(self):
        mock_render = await self._handle(self._lenny("borrow", self.BORROW_URL))
        mock_render.assert_called_once()
        assert mock_render.call_args.kwargs["url"] == self.BORROW_URL

    @pytest.mark.asyncio
    async def test_an_open_access_acquisition_is_still_forwarded(self):
        url = "https://lennyforlibraries.org/v1/api/items/37044817/read"
        mock_render = await self._handle(self._lenny("open-access", url), action="read")
        assert mock_render.call_args.kwargs["url"] == url

    @pytest.mark.asyncio
    async def test_a_sample_acquisition_is_forwarded_to_the_provider(self):
        """A "Preview" web link (#12345): read_button.html sends it here with
        action=read, and it used to fall through to a bare archive.org/stream/."""
        url = "https://gallica.bnf.fr/ark:/12148/bpt6k3398372s"
        mock_render = await self._handle(self._lenny("sample", url), action="read")
        mock_render.assert_called_once()
        assert mock_render.call_args.kwargs["url"] == url


class TestMediatedProviderBorrow:
    """A borrow Open Library runs itself rather than handing off (#13688).

    The difference is one kwarg to one template, and it is the difference
    between the patron finishing on the book page they started on and
    finishing on another library's website.
    """

    BORROW_URL = "https://lennyforlibraries.org/v1/api/items/46539165/borrow"
    MEDIATED_URL = "/borrow/lenny/OL46539165M"

    @staticmethod
    def _provider(access: AcquisitionAccessLiteral = "borrow"):
        provider = MagicMock()
        provider.short_name = "lenny"
        provider.get_acquisitions.return_value = [
            Acquisition(
                access=access,
                format="web",
                price=None,
                url=TestMediatedProviderBorrow.BORROW_URL,
                provider_name="lenny",
            )
        ]
        return provider

    async def _handle(self, provider, mediated, action="borrow"):
        edition = _mock_edition(ocaid=None, key="/books/OL46539165M")
        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=provider),
            patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=None),
            patch("openlibrary.plugins.upstream.borrow.render_jinja_template") as mock_render,
            patch("openlibrary.plugins.upstream.lenny.mediated_borrow", return_value=mediated) as mock_mediated,
        ):
            mock_site.get.return_value.get.return_value = edition
            result = await borrow.handle_borrow_async("/books/OL46539165M", borrow.BorrowParams(action=action), s3_cookie=None)
        return result, mock_render, mock_mediated

    @pytest.mark.asyncio
    async def test_a_configured_node_sends_the_patron_straight_to_the_handshake(self):
        result, _render, _mediated = await self._handle(self._provider(), self.MEDIATED_URL)
        assert result == borrow.BorrowRedirect(self.MEDIATED_URL)

    @pytest.mark.asyncio
    async def test_a_configured_node_shows_no_interstitial(self):
        """Asserted alongside the redirect, not instead of it: "no
        interstitial" is also true of a 404."""
        result, mock_render, _mediated = await self._handle(self._provider(), self.MEDIATED_URL)
        assert isinstance(result, borrow.BorrowRedirect)
        mock_render.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unconfigured_node_still_sees_the_third_party_interstitial(self):
        """#13686's behaviour, unchanged: no credentials means the node's own
        sign-in, which really is a handoff."""
        result, mock_render, _mediated = await self._handle(self._provider(), None)
        assert not isinstance(result, borrow.BorrowRedirect)
        assert mock_render.call_args.kwargs["url"] == self.BORROW_URL

    @pytest.mark.asyncio
    async def test_the_handshake_is_asked_about_by_edition_key(self):
        _result, _render, mock_mediated = await self._handle(self._provider(), self.MEDIATED_URL)
        mock_mediated.assert_called_once_with("/books/OL46539165M")

    @pytest.mark.asyncio
    async def test_an_open_access_title_is_never_routed_through_the_handshake(self):
        """There is no loan to create, so there is nothing to authorize. Asking
        at all would be a database read on every Read button."""
        result, mock_render, mock_mediated = await self._handle(
            self._provider("open-access"),
            self.MEDIATED_URL,
            action="read",
        )
        mock_mediated.assert_not_called()
        assert not isinstance(result, borrow.BorrowRedirect)
        assert mock_render.call_args.kwargs["url"] == self.BORROW_URL


class TestInterstitialWording:
    """The screen a patron sees before being handed to somebody else's site."""

    LIBRARY = Markup("<strong>Archive Labs Lenny</strong>")

    def _render(self, url="https://standardebooks.org/x"):
        return render_jinja_template(
            "interstitial.html.jinja",
            url=url,
            book_provider=self.LIBRARY,
            wait=5,
        )

    @pytest.fixture(autouse=True)
    def context(self, request_context_fixture):
        request_context_fixture(lang="en")

    def test_a_hand_off_still_warns_that_the_book_is_elsewhere(self):
        """#13690's path, and every other Trusted Book Provider: unchanged."""
        html = self._render()
        assert "third-party Open Library Trusted Book Provider" in html
        assert 'href="https://standardebooks.org/x"' in html

    def test_a_hand_off_still_names_the_provider(self):
        assert "<strong>Archive Labs Lenny</strong>" in self._render()

    def test_a_hand_off_still_offers_a_way_out(self):
        assert "close-window" in self._render()

    def test_the_countdown_line_renders_a_real_link(self):
        """Guards against autoescape turning the anchor itself into text:
        under autoescape `~` escapes every non-Markup operand."""
        assert '<a href="https://standardebooks.org/x">https://standardebooks.org/x</a>' in self._render()

    def test_the_url_is_html_escaped_in_the_link(self):
        """An https URL can still carry a quote, so this escaping is what
        keeps it inside the href attribute."""
        html = self._render(url='https://e.test/?a="><img src=x onerror=alert(1)>')
        assert "<img src=x" not in html
        assert '<a href="https://e.test/?a=&#34;&gt;&lt;img src=x onerror=alert(1)&gt;">' in html


class TestBorrowStatusCallback:
    def _get(self, callback, monkeypatch):
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)
        edition = _mock_edition(works=[])
        edition.get_available_loans.return_value = []
        edition.get = lambda name, default=None: default
        with (
            patch("openlibrary.plugins.upstream.borrow.web.input", return_value=web.storage(callback=callback)),
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
        ):
            mock_site.get.return_value.get.return_value = edition
            return borrow.borrow_status().GET("/books/OL1M")

    def test_valid_callback_wraps_the_json(self, monkeypatch):
        result = self._get("handle_status", monkeypatch)
        assert result.rawtext.startswith("handle_status ( {")
        assert ("X-Content-Type-Options", "nosniff") in web.ctx.headers

    def test_invalid_callback_is_rejected(self, monkeypatch):
        with pytest.raises(web.badrequest):
            self._get("alert(1)//", monkeypatch)
