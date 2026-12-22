import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from bs4 import BeautifulSoup

from infogami.utils import macro
from openlibrary.core import cache, lending
from openlibrary.core.jinja import render_jinja_macro
from openlibrary.utils.request_context import RequestContextVars, req_context


@pytest.mark.asyncio
class TestGroundtruthAvailability:
    @pytest.fixture
    def post(self, monkeypatch):
        post = AsyncMock()
        monkeypatch.setattr(lending.ia, "get_async_session", lambda: SimpleNamespace(post=post))
        monkeypatch.setattr(lending, "get_ol_env", lambda: SimpleNamespace(LOCAL_DEV=False))
        return post

    async def test_raises_transport_errors(self, post):
        post.side_effect = httpx2.ConnectError("Availability server unavailable")
        with pytest.raises(httpx2.ConnectError):
            await lending.get_groundtruth_availability_async("test-item", {})

    @pytest.mark.parametrize(
        ("status", "content"),
        [
            (400, b'{"error": "The supplied identifier does not exist on Archive.org."}'),
            (503, b'{"lending_status": {"is_lendable": true}}'),
        ],
    )
    async def test_http_errors_return_no_lending_status(self, post, status, content):
        post.return_value = httpx2.Response(status, content=content, request=httpx2.Request("POST", "https://archive.org/services/loans/loan/"))
        assert await lending.get_groundtruth_availability_async("test-item", {}) == {}


@pytest.mark.usefixtures("request_context_fixture")
class TestAddAvailability:
    def test_reads_ocaids(self, monkeypatch):
        async def mock_get_availability_async(id_type, ocaids):
            return {"foo": {"status": "available"}}

        monkeypatch.setattr(lending, "get_availability_async", mock_get_availability_async)

        f = lending.add_availability
        assert f([{"ocaid": "foo"}]) == [{"ocaid": "foo", "availability": {"status": "available"}}]
        assert f([{"identifier": "foo"}]) == [{"identifier": "foo", "availability": {"status": "available"}}]
        assert f([{"ia": "foo"}]) == [{"ia": "foo", "availability": {"status": "available"}}]
        assert f([{"ia": ["foo"]}]) == [{"ia": ["foo"], "availability": {"status": "available"}}]

    def test_handles_ocaid_none(self):
        f = lending.add_availability
        assert f([{}]) == [{}]

    def test_handles_availability_none(self, monkeypatch):
        async def mock_get_availability_async(id_type, ocaids):
            return {"foo": {"status": "error"}}

        monkeypatch.setattr(lending, "get_availability_async", mock_get_availability_async)

        f = lending.add_availability
        r = f([{"ocaid": "foo"}])
        print(r)
        assert r[0]["availability"]["status"] == "error"

    def test_ebook_access_availability_never_asks_the_service(self, monkeypatch):
        monkeypatch.setattr(lending, "get_availability_async", AsyncMock(side_effect=AssertionError("asked the availability service")))

        borrowable, public, unknown = lending.add_ebook_access_availability(
            [{"ia": ["foo"], "ebook_access": "borrowable"}, {"ia": ["bar"], "ebook_access": "public"}, {"ia": ["baz"], "ebook_access": None}]
        )
        assert borrowable["availability"]["status"] == "borrow_available"
        assert borrowable["availability"]["from_ebook_access"]
        assert public["availability"]["status"] == "open"
        assert "availability" not in unknown


class TestGetAvailability:
    @pytest.fixture(autouse=True)
    def setup_context(self):
        """Set up RequestContextVars with specific values for this test class."""
        token = req_context.set(
            RequestContextVars(
                x_forwarded_for="ol-internal",
                user_agent="test-user-agent",
                lang=None,
                solr_editions=True,
                print_disabled=False,
                is_bot=False,
            )
        )
        yield
        # Cleanup
        req_context.reset(token)

    @pytest.fixture
    def availability_cache(self):
        return cache.valkey_cache

    def test_cache(self, availability_cache):
        mock_get = AsyncMock()
        with patch(
            "openlibrary.core.ia.get_async_session",
            return_value=SimpleNamespace(get=mock_get),
        ):
            mock_response = AsyncMock()
            mock_response.json = Mock(
                return_value={
                    "success": True,
                    "responses": {"foo": {"status": "open"}},
                }
            )
            mock_response.raise_for_status = Mock()
            mock_get.return_value = mock_response

            foo_expected = {
                "status": "open",
                "identifier": "foo",
                "is_restricted": False,
                "is_browseable": False,
                "__src__": "core.models.lending.get_availability",
            }
            bar_expected = {
                "status": "error",
                "identifier": "bar",
                "is_restricted": True,
                "is_browseable": False,
                "__src__": "core.models.lending.get_availability",
            }

            r = lending.get_availability("identifier", ["foo"])
            assert mock_get.call_count == 1
            assert r == {"foo": foo_expected}

            # Should not make a call to the API again
            r2 = lending.get_availability("identifier", ["foo"])
            assert mock_get.call_count == 1
            assert r2 == {"foo": foo_expected}

            # Now should make a call for just the new identifier
            mock_response.json = Mock(
                return_value={
                    "success": True,
                    "responses": {"bar": {"status": "error"}},
                }
            )
            r3 = lending.get_availability("identifier", ["foo", "bar"])
            assert mock_get.call_count == 2
            assert mock_get.call_args[1]["params"]["identifier"] == "bar"
            assert r3 == {"foo": foo_expected, "bar": bar_expected}
            assert availability_cache.get(cache.build_cache_key("lending.get_availability", "identifier", "bar")) == bar_expected

    def test_an_async_caller_off_the_bridge_reads_the_cache(self, availability_cache):
        key = cache.build_cache_key("lending.get_availability", "identifier", "foo")
        availability_cache.set(key, {"status": "open", "identifier": "foo"})
        with patch("openlibrary.core.ia.get_async_session") as session:
            assert asyncio.run(lending.get_availability_async("identifier", ["foo"])) == {"foo": {"status": "open", "identifier": "foo"}}
        session.assert_not_called()

    def test_custom_timeout_is_forwarded(self, availability_cache):
        mock_response = AsyncMock()
        mock_response.json = Mock(return_value={"success": True, "responses": {"foo": {"status": "open"}}})
        mock_response.raise_for_status = Mock()
        mock_get = AsyncMock(return_value=mock_response)
        with patch("openlibrary.core.ia.get_async_session", return_value=SimpleNamespace(get=mock_get)):
            asyncio.run(lending.get_availability_async("identifier", ["foo"], request_timeout=3))
        assert mock_get.call_args.kwargs["timeout"] == 3

    def test_service_error_preserves_cache_and_marks_error(self, availability_cache):
        key = cache.build_cache_key("lending.get_availability", "identifier", "cached")
        availability_cache.set(key, {"status": "open", "identifier": "cached"})
        mock_response = AsyncMock()
        mock_response.json = Mock(return_value={"success": False, "error": "backend busy"})
        mock_response.raise_for_status = Mock()
        mock_get = AsyncMock(return_value=mock_response)
        with patch("openlibrary.core.ia.get_async_session", return_value=SimpleNamespace(get=mock_get)):
            result = asyncio.run(lending.get_availability_async("identifier", ["cached", "uncached"]))
        assert result["cached"] == {"status": "open", "identifier": "cached"}
        assert result["uncached"]["status"] == "error"
        assert result["error"] == "service_error"


@pytest.mark.usefixtures("request_context_fixture")
class TestGetLendingState:
    def test_get_lending_state_borrowed(self, mock_site):
        doc = {"key": "/books/OL1M", "loan": {"expiry": "tomorrow"}}
        assert lending.get_lending_state(doc) == "borrowed"

    def test_get_lending_state_partner(self, mock_site):
        mock_provider = Mock()
        mock_provider.short_name = "betterworldbooks"
        with patch("openlibrary.book_providers.get_book_provider", return_value=mock_provider):
            doc = {}
            assert lending.get_lending_state(doc) == "partner"

    def test_get_lending_state_open(self, mock_site):
        mock_provider = Mock()
        mock_provider.short_name = "ia"
        with patch("openlibrary.book_providers.get_book_provider", return_value=mock_provider):
            doc = {"availability": {"is_readable": True}}
            assert lending.get_lending_state(doc) == "open"

            doc = {"availability": {"status": "open"}}
            assert lending.get_lending_state(doc) == "open"

    def test_get_lending_state_printdisabled(self, mock_site):
        mock_provider = Mock()
        mock_provider.short_name = "ia"
        mock_user = Mock()
        mock_user.is_printdisabled.return_value = True
        mock_user.get_user_waiting_loans.return_value = None
        mock_user.get_loan_for.return_value = None

        with patch("openlibrary.book_providers.get_book_provider", return_value=mock_provider):
            doc = {"ocaid": "foo"}
            assert lending.get_lending_state(doc, user=mock_user) == "printdisabled"

    def test_get_lending_state_lendable(self, mock_site):
        mock_provider = Mock()
        mock_provider.short_name = "ia"
        with patch("openlibrary.book_providers.get_book_provider", return_value=mock_provider):
            doc = {"availability": {"is_lendable": True, "available_to_borrow": True}}
            assert lending.get_lending_state(doc) == "borrowable"

            doc = {"availability": {"is_lendable": True, "available_to_waitlist": True}}
            assert lending.get_lending_state(doc) == "waitlist"

            doc = {"availability": {"is_lendable": True}}
            assert lending.get_lending_state(doc) == "checkedout"

    def test_get_lending_state_preview(self, mock_site):
        mock_provider = Mock()
        mock_provider.short_name = "ia"
        with patch("openlibrary.book_providers.get_book_provider", return_value=mock_provider):
            doc = {"ocaid": "foo", "availability": {"is_previewable": True}}
            assert lending.get_lending_state(doc) == "preview_only"

    def test_get_lending_state_locate(self, mock_site):
        mock_provider = Mock()
        mock_provider.short_name = "ia"
        with patch("openlibrary.book_providers.get_book_provider", return_value=mock_provider):
            doc = {}
            assert lending.get_lending_state(doc) == "locate"

    def test_get_lending_state_waiting_loan(self, mock_site):
        # Case A: User is on waitlist, but it is not their turn yet (position > 1 or status != available)
        mock_user = Mock()
        mock_user.is_printdisabled.return_value = False
        mock_user.get_user_waiting_loans.return_value = {"status": "waiting", "position": 2}
        mock_user.get_loan_for.return_value = None

        mock_ia_provider = Mock()
        mock_ia_provider.short_name = "ia"

        with patch("openlibrary.book_providers.get_book_provider_by_name", return_value=mock_ia_provider):
            # General availability says waitlist is closed (i.e. 'checkedout')
            doc = {"key": "/books/OL1M", "ocaid": "foo", "availability": {"is_lendable": True, "available_to_waitlist": False}}
            # Proves that without check_loan_status=True, we ignore the waitlist and return "checkedout"
            assert lending.get_lending_state(doc, user=mock_user, check_loan_status=False) == "checkedout"
            # Proves that enabling check_loan_status=True successfully resolves to "waitlist"
            assert lending.get_lending_state(doc, user=mock_user, check_loan_status=True) == "waitlist"

        # Case B: It is the user's turn to borrow (position 1, status available)
        mock_user.get_user_waiting_loans.return_value = {"status": "available", "position": 1}
        with patch("openlibrary.book_providers.get_book_provider_by_name", return_value=mock_ia_provider):
            # General availability has the book as borrowable now that it's their turn
            doc = {"key": "/books/OL1M", "ocaid": "foo", "availability": {"is_lendable": True, "available_to_borrow": True}}
            assert lending.get_lending_state(doc, user=mock_user, check_loan_status=True) == "borrowable"

        # Case C: User is on waitlist, but they are printdisabled (or book is readable/borrowable)
        mock_user.get_user_waiting_loans.return_value = {"status": "waiting", "position": 2}
        mock_user.is_printdisabled.return_value = True
        with patch("openlibrary.book_providers.get_book_provider_by_name", return_value=mock_ia_provider):
            doc = {"key": "/books/OL1M", "ocaid": "foo", "availability": {"is_lendable": True, "available_to_waitlist": False}}
            assert lending.get_lending_state(doc, user=mock_user, check_loan_status=True) == "printdisabled"

        mock_user.is_printdisabled.return_value = False
        with patch("openlibrary.book_providers.get_book_provider_by_name", return_value=mock_ia_provider):
            doc = {"key": "/books/OL1M", "ocaid": "foo", "availability": {"is_readable": True, "is_lendable": True}}
            assert lending.get_lending_state(doc, user=mock_user, check_loan_status=True) == "open"


@pytest.mark.asyncio
async def test_get_checked_out_async(monkeypatch):
    availabilities = {
        "out00": {"status": "borrow_unavailable"},
        "in00": {"status": "borrow_available"},
        "open00": {"status": "open"},
        "error": "request_timeout",
    }
    monkeypatch.setattr(lending, "get_availability_async", AsyncMock(return_value=availabilities))

    assert await lending.get_checked_out_async(["out00", "in00", "open00"]) == {"out00"}


def test_get_loan_queries_ia_once(monkeypatch):
    mock_api = Mock()
    mock_api.get_loan.return_value = {"identifier": "foo00bar"}
    monkeypatch.setattr(lending, "ia_lending_api", mock_api)
    monkeypatch.setattr(lending.Loan, "from_ia_loan", staticmethod(lambda d: ("loan", d)))

    assert lending.get_loan("foo00bar") == ("loan", {"identifier": "foo00bar"})
    mock_api.get_loan.assert_called_once_with("foo00bar")


@pytest.mark.asyncio
async def test_find_loans_async_posts_with_the_async_client(monkeypatch):
    response = Mock()
    response.json.return_value = {"result": [{"identifier": "foo00bar"}]}
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(lending.ia, "get_async_session", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(lending.ia.session, "post", Mock(side_effect=AssertionError("sync client used")))

    assert await lending.ia_lending_api.find_loans_async(userid="@reader") == [{"identifier": "foo00bar"}]
    assert post.await_args.kwargs["data"]["method"] == "loan.query"
    assert post.await_args.kwargs["data"]["userid"] == "@reader"


@pytest.mark.asyncio
async def test_get_loans_of_user_async_rehydrates_the_cache(monkeypatch):
    monkeypatch.setattr(lending.OpenLibraryAccount, "get_by_username", Mock(return_value=SimpleNamespace(itemname="@reader")))
    find_loans = AsyncMock(return_value=[{"identifier": "foo00bar"}])
    monkeypatch.setattr(lending.ia_lending_api, "find_loans_async", find_loans)
    monkeypatch.setattr(lending.Loan, "from_ia_loan", staticmethod(lambda d: {"ocaid": d["identifier"]}))
    cache_set = Mock()
    monkeypatch.setattr(lending.get_cached_loans_of_user, "cache_set", cache_set)

    assert await lending.get_loans_of_user_async("/people/reader") == [{"ocaid": "foo00bar"}]
    find_loans.assert_awaited_once_with(userid="@reader")
    assert cache_set.call_args.args[:3] == (("/people/reader",), {}, [{"ocaid": "foo00bar"}])


@pytest.mark.asyncio
class TestLendingApiPostAsync:
    LOAN_API = httpx2.Request("POST", "https://archive.org/services/openlibrary.php")

    @pytest.fixture
    def respond(self, monkeypatch):
        def respond(status: int, content: bytes):
            post = AsyncMock(return_value=httpx2.Response(status, content=content, request=self.LOAN_API))
            monkeypatch.setattr(lending.ia, "get_async_session", lambda: SimpleNamespace(post=post))

        return respond

    async def test_a_server_error_raises_instead_of_reading_as_no_loans(self, respond):
        respond(503, b"<html>Service Unavailable</html>")
        with pytest.raises(httpx2.HTTPStatusError):
            await lending.ia_lending_api.find_loans_async(userid="@reader")

    @pytest.mark.parametrize("status", [302, 403, 429])
    async def test_a_non_json_error_raises_instead_of_reading_as_no_loans(self, respond, status):
        respond(status, b"<html>Too Many Requests</html>")
        with pytest.raises(httpx2.HTTPStatusError):
            await lending.ia_lending_api.find_loans_async(userid="@reader")

    async def test_a_client_error_body_is_still_read(self, respond):
        respond(400, b'{"status": "error", "result": []}')
        assert await lending.ia_lending_api.find_loans_async(userid="@reader") == []

    @pytest.mark.parametrize("content", [b"null", b"[]", b'"oops"', b'{"result": null}'])
    async def test_an_unexpected_body_reads_as_no_loans(self, respond, content):
        respond(200, content)
        assert await lending.ia_lending_api.find_loans_async(userid="@reader") == []
        assert await lending.ia_lending_api.query_async(userid="@reader", identifier="foo00bar") is None


@pytest.mark.usefixtures("request_context_fixture")
class TestGetLoanHistoryData:
    """parse_s3_cookie() is annotated `dict | None` and legitimately returns
    None for a patron with no `s3` cookie. s3_loan_api() then does
    `s3_keys | kwargs`, which raises
    TypeError: unsupported operand type(s) for |: 'NoneType' and 'dict'.

    This matters because /account/loans calls get_loan_history_data() directly
    and is not wrapped in a try/except, so the whole page 500s -- a page that
    rendered fine before loan history was folded into it.
    """

    def test_returns_empty_history_when_patron_has_no_s3_keys(self):
        response = Mock()
        response.json.return_value = {"history": {"items": []}}
        with (
            patch.object(lending.OpenLibraryAccount, "get_by_username", return_value=Mock()),
            patch("openlibrary.core.lending.parse_s3_cookie", return_value=None),
            patch("openlibrary.core.lending.s3_loan_api", return_value=response) as mock_api,
            patch("openlibrary.core.lending.get_items_and_add_availability", return_value={}),
        ):
            result = lending.get_loan_history_data("someuser", page=1, s3_cookie="irrelevant")

        # Must short-circuit: calling the real s3_loan_api with None keys raises
        # TypeError on `s3_keys | kwargs`, which 500s /account/loans.
        mock_api.assert_not_called()
        assert result["docs"] == []
        assert result["show_next"] is False
        assert result["page"] == 1

    def test_real_s3_loan_api_cannot_take_none_keys(self):
        """Documents why the guard above is needed, at the boundary itself."""
        with pytest.raises(TypeError):
            lending.s3_loan_api(s3_keys=None, action="user_borrow_history", limit=1)

    def test_still_queries_ia_when_s3_keys_are_present(self):
        """Guard against 'fixing' the above by disabling history for everyone."""
        response = Mock()
        response.json.return_value = {"history": {"items": []}}
        with (
            patch.object(lending.OpenLibraryAccount, "get_by_username", return_value=Mock()),
            patch("openlibrary.core.lending.parse_s3_cookie", return_value={"access": "a", "secret": "s"}),
            patch("openlibrary.core.lending.s3_loan_api", return_value=response) as mock_api,
            patch("openlibrary.core.lending.get_items_and_add_availability", return_value={}),
        ):
            result = lending.get_loan_history_data("someuser", page=1, s3_cookie="irrelevant")

        mock_api.assert_called_once()
        assert result["docs"] == []

    def test_unknown_account_raises_account_not_found(self):
        with (
            patch.object(lending.OpenLibraryAccount, "get_by_username", return_value=None),
            patch("openlibrary.core.lending.s3_loan_api") as mock_api,
            pytest.raises(lending.AccountNotFoundError),
        ):
            lending.get_loan_history_data("nobody", page=1, s3_cookie="irrelevant")

        mock_api.assert_not_called()


def test_editions_for_availability_skips_the_error_of_a_failed_request():
    # A timed-out availability request answers with "error" and "details" strings beside the items.
    answer = {
        "ocaid1": {"status": "error", "openlibrary_edition": "OL1M"},
        "ocaid2": {"status": "error"},
        "error": "request_timeout",
        "details": "timed out",
    }
    edition = SimpleNamespace(ocaid="ocaid1")
    with patch.object(lending, "site", Mock(**{"get.return_value.get_many.return_value": [edition]})) as site:
        assert lending.editions_for_availability(answer) == {"ocaid1": edition}
    site.get.return_value.get_many.assert_called_once_with(["/books/OL1M"])
    assert edition.availability == answer["ocaid1"]


@pytest.mark.usefixtures("request_context_fixture")
class TestGetReadButtonState:
    def test_an_available_book_borrows_with_a_login_intent(self):
        button = lending.get_read_button_state("foo", borrow=True, edition_key="OL1M", book_title="Dune")
        assert (button.action, button.label, button.analytics_action) == ("borrow", "Borrow", "Borrow")
        assert button.intent_attrs == {"data-action": "Borrow", "data-title": "Dune", "data-type": "book", "data-resumeurl": "/books/OL1M"}
        assert button.login_intent

    def test_a_signed_in_patron_borrows_without_the_login_intent(self):
        button = lending.get_read_button_state("foo", borrow=True, edition_key="OL1M", signed_in=True)
        assert button.intent_attrs
        assert not button.login_intent

    def test_a_held_loan_reads_instead_of_borrowing(self):
        button = lending.get_read_button_state("foo", borrow=True, loan={"userid": "@u1"})
        assert (button.action, button.label) == ("read", "Read")
        assert button.loan_userid == "@u1"
        assert button.intent_attrs == {}

    def test_print_disabled_access_wins_over_borrow(self):
        button = lending.get_read_button_state("foo", borrow=True, printdisabled=True)
        assert (button.action, button.label, button.analytics_action) == ("read", "Special Access", "PrintDisabled")

    def test_a_custom_label_only_applies_to_borrow(self):
        assert lending.get_read_button_state("foo", borrow=True, label="Lend me").label == "Lend me"
        assert lending.get_read_button_state("foo", label="Lend me").label == "Read"

    def test_listen_adds_the_read_aloud_link_and_menu(self):
        button = lending.get_read_button_state("foo", listen=True)
        assert button.listen_url == "/borrow/ia/foo?ref=ol&_autoReadAloud=show"
        assert button.listen_analytics_action == "ReadListen"
        assert button.show_menu

    def test_carousels_get_no_menu(self):
        assert not lending.get_read_button_state("foo", listen=True, edition_key="OL1M", in_carousel=True).show_menu

    def test_a_borrow_without_an_edition_has_no_return_page(self):
        assert "data-resumeurl" not in lending.get_read_button_state("foo", borrow=True).intent_attrs

    def test_a_loan_without_a_userid_omits_it(self):
        assert lending.get_read_button_state("foo", loan={"expiry": "2026-12-10"}).loan_userid is None


class TestReadButtonMacro:
    """The rendered markup, which the state tests above cannot see: the login-intent
    class, the escaped intent attributes, and the reading-options menu."""

    @pytest.fixture
    def render(self, render_template, request_context_fixture):
        request_context_fixture(lang="en")
        macro.load_macros("openlibrary", lazy=True)

        def _render(signed_in=False, edition_key=None, **kwargs) -> BeautifulSoup:
            button = lending.get_read_button_state("foo", edition_key=edition_key, signed_in=signed_in, **kwargs)
            html = render_jinja_macro("ReadButton.html.jinja", "read_button", button=button, edition_key=edition_key, track_pattern="CTAClick|{action}")
            return BeautifulSoup(str(html), "html.parser")

        return _render

    def test_a_signed_out_borrow_carries_the_login_intent(self, render):
        link = render(borrow=True, edition_key="OL1M", book_title='Say "Hi" & <bye>').select_one("a.cta-btn")
        assert "js-login-intent" in link["class"]
        assert link["data-title"] == 'Say "Hi" & <bye>'
        assert link["data-resumeurl"] == "/books/OL1M"
        assert link["data-ol-link-track"] == "CTAClick|Borrow"

    def test_a_signed_in_borrow_has_no_login_intent(self, render):
        link = render(signed_in=True, borrow=True, edition_key="OL1M").select_one("a.cta-btn")
        assert "js-login-intent" not in link["class"]

    def test_a_held_loan_reads_with_the_userid(self, render):
        link = render(loan={"userid": "@u1"}, edition_key="OL1M").select_one("a.cta-btn")
        assert link.get_text() == "Read"
        assert link["data-userid"] == "@u1"

    def test_listen_and_an_edition_add_the_menu(self, render):
        html = render(listen=True, edition_key="OL1M")
        listen = html.select_one(".cta-dropper ol-popover a[href*=_autoReadAloud]")
        assert listen["title"] == "Read ebook from Internet Archive using Read Aloud"
        assert listen["data-ol-link-track"] == "CTAClick|ReadListen"
        assert html.select_one('a[href="/books/OL1M/-/borrow?action=locate"]')

    def test_a_carousel_card_has_no_menu(self, render):
        html = render(listen=True, edition_key="OL1M", in_carousel=True)
        assert html.select_one("a.cta-btn")
        assert not html.select_one("ol-popover")
