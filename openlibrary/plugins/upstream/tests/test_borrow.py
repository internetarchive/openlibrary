"""Tests for the shared /borrow logic and its legacy web.py adapter."""

import base64
import hashlib
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import web
from cryptography.fernet import Fernet, InvalidToken
from markupsafe import Markup

from openlibrary.book_providers import Acquisition, AcquisitionAccessLiteral
from openlibrary.core import cache
from openlibrary.core.jinja import render_jinja_template
from openlibrary.mocks import mock_memcache
from openlibrary.plugins.upstream import borrow


def _mock_edition(**attrs):
    edition = MagicMock()
    for name, value in attrs.items():
        setattr(edition, name, value)
    return edition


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

    def _handle(self, action, *, is_post):
        """Drive handle_borrow() for a logged-in patron who holds a loan, with
        every external collaborator mocked, and return (result, s3_loan_api)."""
        user = MagicMock(key="/people/reader")
        user.has_borrowed.return_value = False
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
            p(patch("openlibrary.plugins.upstream.borrow.stats"))
            s3_loan_api = p(patch("openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async"))
            result = borrow.handle_borrow(
                "/books/OL1M",
                borrow.BorrowParams(action=action),
                s3_cookie="s3-token",
                is_post=is_post,
            )
        return result, s3_loan_api

    @pytest.mark.parametrize("action", MUTATING_ACTIONS)
    def test_get_does_not_reach_the_loan_api(self, action):
        """The core CSRF fix: a GET must never call the loan/waitlist API."""
        _result, s3_loan_api = self._handle(action, is_post=False)
        s3_loan_api.assert_not_called()

    @pytest.mark.parametrize("action", MUTATING_ACTIONS)
    def test_get_bounces_to_the_edition_page(self, action):
        result, _s3_loan_api = self._handle(action, is_post=False)
        assert result == borrow.BorrowRedirect("/books/OL1M/Some_Title")

    @pytest.mark.parametrize("action", MUTATING_ACTIONS)
    def test_post_still_reaches_the_loan_api(self, action):
        """The fix must not break the legitimate POST path."""
        _result, s3_loan_api = self._handle(action, is_post=True)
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
    def test_the_cached_entry_is_removed(self, action, memoized_name):
        user = MagicMock(key="/people/reader")
        user.has_borrowed.return_value = False
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M", title="Some Title")
        edition.url.return_value = "/books/OL1M/Some_Title"
        memoized = cache.memcache_memoize(lambda user_key: [], key_prefix=f"test.{memoized_name}")
        memoized._memcache = mock_memcache.Client([])
        memoized.memcache_set((user.key,), {}, ["stale"], 0)
        assert memoized.memcache_get((user.key,), {}) is not None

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
            p(patch("openlibrary.plugins.upstream.borrow.stats"))
            p(patch("openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async"))
            borrow.handle_borrow("/books/OL1M", borrow.BorrowParams(action=action), s3_cookie="s3-token", is_post=True)

        assert memoized.memcache_get((user.key,), {}) is None


class TestBorrowPostCore:
    def test_not_found(self):
        with patch("openlibrary.plugins.upstream.borrow.site") as mock_site:
            mock_site.get.return_value.get.return_value = None
            result = borrow.handle_borrow("/books/OL1M", borrow.BorrowParams(), s3_cookie=None)

        assert result == borrow.BorrowNotFound()

    def test_locate_action_redirects_to_worldcat(self):
        edition = _mock_edition()
        edition.get_worldcat_url.return_value = "https://search.worldcat.org/title/1"

        with patch("openlibrary.plugins.upstream.borrow.site") as mock_site:
            mock_site.get.return_value.get.return_value = edition
            result = borrow.handle_borrow("/books/OL1M", borrow.BorrowParams(action="locate"), s3_cookie=None)

        assert result == borrow.BorrowRedirect("https://search.worldcat.org/title/1")

    def test_not_logged_in_redirects_to_login_and_clears_login_cookie(self):
        edition = _mock_edition(ocaid="ocaid123", key="/books/OL1M")
        edition.url.return_value = "/books/OL1M/Some_Title"

        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=None),
            patch("openlibrary.plugins.upstream.borrow.lending.get_availability_async", return_value={}),
            patch("openlibrary.plugins.upstream.borrow.accounts.get_current_user", return_value=None),
        ):
            mock_site.get.return_value.get.return_value = edition
            result = borrow.handle_borrow("/books/OL1M", borrow.BorrowParams(), s3_cookie=None)

        assert isinstance(result, borrow.BorrowRedirect)
        assert result.clear_login_cookie is True
        assert result.url.startswith("/account/login?redirect=")
        assert "action%3Dborrow" in result.url

    def test_lending_limit_hit_returns_flash_and_redirect_to_key(self):
        # A real key: the borrow clears this reader's cached home page section, keyed by username.
        user = MagicMock(key="/people/reader")
        user.has_borrowed.return_value = False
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
            patch("openlibrary.plugins.upstream.borrow.user_can_borrow_edition_async", return_value="borrow"),
            patch(
                "openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async",
                side_effect=borrow.lending.PatronAccessException,
            ),
        ):
            mock_site.get.return_value.get.return_value = edition
            result = borrow.handle_borrow("/books/OL1M", borrow.BorrowParams(), s3_cookie=None)

        assert isinstance(result, borrow.BorrowRedirect)
        assert result.url == "/books/OL1M"
        assert result.flash is not None
        assert result.flash[0] == "error"


class TestProviderBorrow:
    """A provider that lends its own copies (Lenny, #13686).

    `handle_borrow` forwarded only `open-access` acquisitions to their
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

    def _handle(self, provider, action="borrow"):
        edition = _mock_edition(ocaid=None, key="/books/OL46539165M")
        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=provider),
            patch("openlibrary.plugins.upstream.borrow.render_jinja_template") as mock_render,
        ):
            mock_site.get.return_value.get.return_value = edition
            borrow.handle_borrow("/books/OL46539165M", borrow.BorrowParams(action=action), s3_cookie=None)
        return mock_render

    def test_a_borrow_acquisition_is_forwarded_to_the_provider(self):
        mock_render = self._handle(self._lenny("borrow", self.BORROW_URL))
        mock_render.assert_called_once()
        assert mock_render.call_args.kwargs["url"] == self.BORROW_URL

    def test_an_open_access_acquisition_is_still_forwarded(self):
        url = "https://lennyforlibraries.org/v1/api/items/37044817/read"
        mock_render = self._handle(self._lenny("open-access", url), action="read")
        assert mock_render.call_args.kwargs["url"] == url

    def test_a_sample_acquisition_is_forwarded_to_the_provider(self):
        """A "Preview" web link (#12345): read_button.html sends it here with
        action=read, and it used to fall through to a bare archive.org/stream/."""
        url = "https://gallica.bnf.fr/ark:/12148/bpt6k3398372s"
        mock_render = self._handle(self._lenny("sample", url), action="read")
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

    def _handle(self, provider, mediated, action="borrow"):
        edition = _mock_edition(ocaid=None, key="/books/OL46539165M")
        with (
            patch("openlibrary.plugins.upstream.borrow.site") as mock_site,
            patch("openlibrary.book_providers.get_book_provider", return_value=provider),
            patch("openlibrary.plugins.upstream.borrow.render_jinja_template") as mock_render,
            patch("openlibrary.plugins.upstream.lenny.mediated_borrow", return_value=mediated) as mock_mediated,
        ):
            mock_site.get.return_value.get.return_value = edition
            result = borrow.handle_borrow("/books/OL46539165M", borrow.BorrowParams(action=action), s3_cookie=None)
        return result, mock_render, mock_mediated

    def test_a_configured_node_sends_the_patron_straight_to_the_handshake(self):
        result, _render, _mediated = self._handle(self._provider(), self.MEDIATED_URL)
        assert result == borrow.BorrowRedirect(self.MEDIATED_URL)

    def test_a_configured_node_shows_no_interstitial(self):
        """Asserted alongside the redirect, not instead of it: "no
        interstitial" is also true of a 404."""
        result, mock_render, _mediated = self._handle(self._provider(), self.MEDIATED_URL)
        assert isinstance(result, borrow.BorrowRedirect)
        mock_render.assert_not_called()

    def test_an_unconfigured_node_still_sees_the_third_party_interstitial(self):
        """#13686's behaviour, unchanged: no credentials means the node's own
        sign-in, which really is a handoff."""
        result, mock_render, _mediated = self._handle(self._provider(), None)
        assert not isinstance(result, borrow.BorrowRedirect)
        assert mock_render.call_args.kwargs["url"] == self.BORROW_URL

    def test_the_handshake_is_asked_about_by_edition_key(self):
        _result, _render, mock_mediated = self._handle(self._provider(), self.MEDIATED_URL)
        mock_mediated.assert_called_once_with("/books/OL46539165M")

    def test_an_open_access_title_is_never_routed_through_the_handshake(self):
        """There is no loan to create, so there is nothing to authorize. Asking
        at all would be a database read on every Read button."""
        result, mock_render, mock_mediated = self._handle(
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


class TestBorrowPostAdapter:
    """Tests the web.py `borrow.POST` translation of outcomes into
    raises/flash-messages/cookies. Mirrors the minimal web.ctx setup used in
    test_account_loans.py's legacy-handler tests."""

    @pytest.fixture(autouse=True)
    def _setup_ctx(self):
        web.ctx.headers = []
        web.ctx.path = "/books/OL1M/borrow"
        web.ctx.home = ""
        web.ctx.realhome = ""
        web.ctx.status = "200 OK"
        web.ctx.query = ""
        web.ctx.env = {"REQUEST_METHOD": "GET", "QUERY_STRING": ""}

    def _post(self, key="/books/OL1M"):
        return borrow.borrow().POST(key)

    def test_not_found_raises_404(self):
        with (
            patch("openlibrary.plugins.upstream.borrow.handle_borrow", return_value=borrow.BorrowNotFound()),
            pytest.raises(web.webapi.HTTPError),
        ):
            self._post()

        assert web.ctx.status.startswith("404")

    def test_redirect_with_flash_sets_flash_and_seeothers(self):
        outcome = borrow.BorrowRedirect("/books/OL1M/Some_Title", flash=("success", "Returned!"))
        with (
            patch("openlibrary.plugins.upstream.borrow.handle_borrow", return_value=outcome),
            patch("openlibrary.plugins.upstream.borrow.add_flash_message") as mock_flash,
            pytest.raises(web.webapi.HTTPError),
        ):
            self._post()

        mock_flash.assert_called_once_with("success", "Returned!")
        assert web.ctx.status.startswith("303")

    def test_permanent_redirect_uses_301(self):
        outcome = borrow.BorrowRedirect("/books/OL1M/Some_Title", permanent=True)
        with (
            patch("openlibrary.plugins.upstream.borrow.handle_borrow", return_value=outcome),
            pytest.raises(web.webapi.HTTPError),
        ):
            self._post()

        assert web.ctx.status.startswith("301")

    def test_clear_login_cookie_calls_setcookie(self):
        outcome = borrow.BorrowRedirect("/account/login?redirect=x", clear_login_cookie=True)
        with (
            patch("openlibrary.plugins.upstream.borrow.handle_borrow", return_value=outcome),
            patch("openlibrary.plugins.upstream.borrow.web.setcookie") as mock_setcookie,
            pytest.raises(web.webapi.HTTPError),
        ):
            self._post()

        mock_setcookie.assert_called_once()

    def test_get_tells_the_core_it_is_not_a_post(self):
        """web.py GET must report is_post=False so the core can keep its
        state-changing actions off GET (GHSA-f6c7-fpxc-7r63)."""
        outcome = borrow.BorrowRedirect("/books/OL1M/Some_Title")
        with (
            patch("openlibrary.plugins.upstream.borrow.handle_borrow", return_value=outcome) as mock_core,
            pytest.raises(web.webapi.HTTPError),
        ):
            borrow.borrow().GET("/books/OL1M")

        assert mock_core.call_args.kwargs["is_post"] is False

    def test_post_tells_the_core_it_is_a_post(self):
        outcome = borrow.BorrowRedirect("/books/OL1M/Some_Title")
        with (
            patch("openlibrary.plugins.upstream.borrow.handle_borrow", return_value=outcome) as mock_core,
            pytest.raises(web.webapi.HTTPError),
        ):
            self._post()

        assert mock_core.call_args.kwargs["is_post"] is True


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


class TestBearerModeBookReader:
    """In bearer mode the loan is authorized with a scoped bearer token and the
    BookReaderAuth link carries an encrypted ``iaBearer`` in place of the
    ``iaAuthToken`` that mints a full Archive.org session (#15059)."""

    def _borrow(self, *, bearer_enabled, access_token="atk-1", refresh_token="rt-1", action="borrow"):
        user = MagicMock(key="/people/reader")
        user.has_borrowed.return_value = False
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
            p(patch("openlibrary.plugins.upstream.borrow.parse_s3_cookie", return_value={"access": "a", "secret": "s"}))
            p(patch("openlibrary.plugins.upstream.borrow.user_can_borrow_edition_async", return_value="borrow"))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_cached_loans_of_user"))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_cached_user_waiting_loans"))
            p(patch("openlibrary.plugins.upstream.borrow.home_member"))
            p(patch("openlibrary.plugins.upstream.borrow.stats"))
            p(patch("openlibrary.plugins.upstream.borrow.oauth2_client.config_scoped_bearer_enabled", bearer_enabled))
            p(patch("openlibrary.plugins.upstream.borrow.parse_refresh_token_cookie", return_value=refresh_token))
            p(patch("openlibrary.plugins.upstream.borrow.oauth2_client.access_token_from_refresh_async", new=AsyncMock(return_value=access_token)))
            p(patch("openlibrary.plugins.upstream.borrow.lending.get_loans_of_user", return_value=[{"book": "/books/OL1M", "_key": "loan-1"}]))
            p(patch("openlibrary.plugins.upstream.borrow.config.ia_access_secret", "test-secret", create=True))
            s3_loan_api = p(patch("openlibrary.plugins.upstream.borrow.lending.s3_loan_api_async"))
            result = borrow.handle_borrow(
                "/books/OL1M",
                borrow.BorrowParams(action=action),
                s3_cookie="s3-token",
                refresh_cookie="refresh-token",
                is_post=True,
            )
        return result, s3_loan_api

    def test_loan_api_called_with_bearer_token(self):
        _result, s3_loan_api = self._borrow(bearer_enabled=True)
        assert s3_loan_api.call_args.kwargs["bearer_token"] == "atk-1"

    @pytest.mark.parametrize("action", ["return", "join-waitinglist", "leave-waitinglist"])
    def test_mutating_actions_also_carry_the_bearer_token(self, action):
        # return_loan / join_waitlist / leave_waitlist each sit in their own elif
        # branch; assert the bearer reaches every one, not just borrow.
        _result, s3_loan_api = self._borrow(bearer_enabled=True, action=action)
        assert s3_loan_api.call_args.kwargs["bearer_token"] == "atk-1"

    def test_redirects_to_auth_link_with_iabearer_not_iaauthtoken(self):
        result, _ = self._borrow(bearer_enabled=True)
        assert isinstance(result, borrow.BorrowRedirect)
        assert "BookReaderAuth.php" in result.url
        assert "iaBearer=" in result.url
        assert "iaAuthToken=" not in result.url
        # The access token is encrypted into iaBearer, never passed in the clear.
        assert "atk-1" not in result.url
        assert "id=ocaid123" in result.url

    def test_flag_off_uses_iaauthtoken_and_no_bearer(self):
        result, s3_loan_api = self._borrow(bearer_enabled=False)
        assert s3_loan_api.call_args.kwargs["bearer_token"] is None
        assert "iaAuthToken=" in result.url
        assert "iaBearer=" not in result.url

    def test_token_exchange_returning_none_falls_back_to_s3_and_iaauthtoken(self):
        # A rejected/unreachable token endpoint yields no bearer; the loan uses
        # the s3 keys and the BookReader opens via the legacy iaAuthToken link.
        result, s3_loan_api = self._borrow(bearer_enabled=True, access_token=None)
        assert s3_loan_api.call_args.kwargs["bearer_token"] is None
        assert "iaAuthToken=" in result.url
        assert "iaBearer=" not in result.url

    def test_flag_on_but_no_refresh_cookie_uses_s3(self):
        result, s3_loan_api = self._borrow(bearer_enabled=True, refresh_token=None)
        assert s3_loan_api.call_args.kwargs["bearer_token"] is None
        assert "iaAuthToken=" in result.url
        assert "iaBearer=" not in result.url


_IA_SECRET = patch("openlibrary.plugins.upstream.borrow.config.ia_access_secret", "test-secret", create=True)


def _derive_key(ia_userid: str, timestamp: str) -> bytes:
    """Reproduce the _seal_bearer key the way Petabox would, from URL inputs."""
    seed = borrow.ia_hash(f"bearer-{ia_userid}-{timestamp}").encode("utf-8")
    return base64.urlsafe_b64encode(hashlib.sha256(seed).digest())


class TestSealBearer:
    """iaBearer is the bearer token encrypted under a key derived from the shared
    ia_access_secret, so only OL and Petabox can recompute the key (#15059)."""

    def test_sealed_bearer_round_trips(self):
        with _IA_SECRET:
            sealed = borrow._seal_bearer("atk-secret", "ia_item", 120)
        timestamp, ciphertext = sealed.split("-", 1)
        with _IA_SECRET:
            key = _derive_key("ia_item", timestamp)
        assert Fernet(key).decrypt(ciphertext.encode("utf-8")).decode("utf-8") == "atk-secret"

    def test_raw_bearer_not_in_sealed_output(self):
        with _IA_SECRET:
            sealed = borrow._seal_bearer("atk-secret", "ia_item", 120)
        assert "atk-secret" not in sealed

    def test_wrong_secret_cannot_decrypt(self):
        # The key derivation depends on ia_access_secret; a different secret yields
        # a different key and Fernet refuses the ciphertext.
        with _IA_SECRET:
            sealed = borrow._seal_bearer("atk-secret", "ia_item", 120)
        timestamp, ciphertext = sealed.split("-", 1)
        with patch("openlibrary.plugins.upstream.borrow.config.ia_access_secret", "other-secret", create=True):
            key = _derive_key("ia_item", timestamp)
        with pytest.raises(InvalidToken):
            Fernet(key).decrypt(ciphertext.encode("utf-8"))

    def test_key_not_derivable_from_cleartext_iaauthtoken_digest(self):
        # make_ia_token publishes ia_hash("{ia_userid}-{timestamp}") in cleartext
        # as iaAuthToken. The seal key is domain-separated ("bearer-" prefix), so
        # that observable digest must NOT reconstruct the key.
        with _IA_SECRET:
            sealed = borrow._seal_bearer("atk-secret", "ia_item", 120)
            timestamp, ciphertext = sealed.split("-", 1)
            auth_digest = borrow.ia_hash(f"ia_item-{timestamp}")  # what an attacker sees in iaAuthToken
        attacker_key = base64.urlsafe_b64encode(hashlib.sha256(auth_digest.encode("utf-8")).digest())
        with pytest.raises(InvalidToken):
            Fernet(attacker_key).decrypt(ciphertext.encode("utf-8"))


class TestMakeBookreaderAuthLink:
    def test_bearer_mode_emits_iabearer_not_iaauthtoken(self):
        with _IA_SECRET:
            url = borrow.make_bookreader_auth_link("loan-1", "ocaid123", "/stream/ocaid123", ia_userid="ia_item", bearer_token="atk-1")
        assert "iaBearer=" in url
        assert "iaAuthToken=" not in url
        assert "atk-1" not in url

    def test_s3_mode_emits_iaauthtoken_not_iabearer(self):
        with _IA_SECRET:
            url = borrow.make_bookreader_auth_link("loan-1", "ocaid123", "/stream/ocaid123", ia_userid="ia_item")
        assert "iaAuthToken=" in url
        assert "iaBearer=" not in url
