"""Tests for the FastAPI /borrow endpoint's outcome translation."""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import patch
from urllib.parse import unquote

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infogami.infobase.client import Site
from openlibrary.fastapi.borrow import _resolve_ocaid_to_olid, pages, router
from openlibrary.plugins.upstream.borrow import BorrowNotFound, BorrowRedirect
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from fastapi import FastAPI


@pytest.fixture
def fastapi_client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    """The borrow routes, with the per-request context the site shell needs."""
    return TestClient(site_page_app(pages, router))


class TestBorrowRoute:
    def test_not_found_returns_404(self, fastapi_client: TestClient):
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=BorrowNotFound()):
            response = fastapi_client.get("/books/OL999M/x/borrow", follow_redirects=False)

        assert response.status_code == 404

    def test_redirect_sets_flash_cookie_in_infogami_shape(self, fastapi_client: TestClient):
        outcome = BorrowRedirect("/books/OL1M/Some_Title", flash=("success", "Returned!"))
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome):
            response = fastapi_client.get("/books/OL1M/x/borrow", follow_redirects=False)

        assert response.status_code == 303
        assert response.headers["location"] == "/books/OL1M/Some_Title"
        # web.py's flash reader percent-decodes the raw cookie value (symmetric
        # with web.setcookie()'s percent-encoding), so this must round-trip the
        # same way rather than being valid JSON directly on the wire.
        assert json.loads(unquote(response.cookies["flash"])) == [{"type": "success", "message": "Returned!"}]

    def test_permanent_redirect_uses_301(self, fastapi_client: TestClient):
        outcome = BorrowRedirect("/books/OL1M/Some_Title", permanent=True)
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome):
            response = fastapi_client.get("/books/OL1M/x/borrow", follow_redirects=False)

        assert response.status_code == 301

    def test_clear_login_cookie_deletes_session_cookie(self, fastapi_client: TestClient):
        outcome = BorrowRedirect("/account/login?redirect=x", clear_login_cookie=True)
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome):
            response = fastapi_client.get("/books/OL1M/x/borrow", follow_redirects=False)

        assert response.status_code == 303
        set_cookie_headers = response.headers.get_list("set-cookie")
        assert any("session=" in h for h in set_cookie_headers)

    def test_interstitial_is_served_in_the_site_shell(self, fastapi_client: TestClient):
        interstitial = '<div id="contentBody" class="interstitial" data-url="https://example.org/book" data-wait="5"></div>'
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=interstitial):
            response = fastapi_client.get("/books/OL1M/x/borrow", follow_redirects=False)

        assert response.status_code == 200
        assert interstitial in response.text
        # The shell loads the JS bundle, whose interstitial.js runs the countdown.
        assert "<html" in response.text
        assert "static/build/js/all.js" in response.text

    def test_slug_segment_is_ignored(self, fastapi_client: TestClient):
        """The slug is required by the route (always present in real links --
        the real title slug, or a placeholder like "-"/"x"), but its value
        doesn't affect the lookup key, which is derived from the olid alone."""
        outcome = BorrowRedirect("/some/target")
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core:
            fastapi_client.get("/books/OL1M/Some_Title/borrow", follow_redirects=False)

        called_key = mock_core.call_args.args[0]
        assert called_key == "/books/OL1M"

    def test_missing_slug_404s(self, fastapi_client: TestClient):
        """The route requires a slug segment; a bare /books/{olid}/borrow
        (no slug) doesn't match at all."""
        response = fastapi_client.get("/books/OL1M/borrow", follow_redirects=False)

        assert response.status_code == 404

    def test_s3_cookie_is_passed_through(self, fastapi_client: TestClient):
        """parse_s3_cookie() needs the raw cookie value, and nothing under
        FastAPI can use web.cookies() to get it, so the route reads the "s3"
        cookie itself and passes it through explicitly."""
        outcome = BorrowRedirect("/some/target")
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core:
            fastapi_client.get(
                "/books/OL1M/x/borrow",
                follow_redirects=False,
                headers={"Cookie": "s3=encrypted-token"},
            )

        assert mock_core.call_args.kwargs["s3_cookie"] == "encrypted-token"

    def test_post_body_action_is_honored(self, fastapi_client: TestClient):
        """Return/waitlist forms POST action in the body, not the query
        string -- must match web.input() semantics (issue #13817)."""
        outcome = BorrowRedirect("/books/OL1M/Some_Title")
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core:
            response = fastapi_client.post(
                "/books/OL1M/x/borrow",
                data={"action": "return", "redirect": "/books/OL1M/Some_Title"},
                follow_redirects=False,
            )

        assert response.status_code == 303
        params = mock_core.call_args.args[1]
        assert params.action == "return"
        assert params.redirect == "/books/OL1M/Some_Title"

    def test_post_body_wins_over_query_params(self, fastapi_client: TestClient):
        """Body wins on conflict, matching web.input() merge order."""
        outcome = BorrowRedirect("/some/target")
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core:
            fastapi_client.post(
                "/books/OL1M/x/borrow?action=borrow",
                data={"action": "return"},
                follow_redirects=False,
            )

        assert mock_core.call_args.args[1].action == "return"

    def test_get_tells_the_core_it_is_not_a_post(self, fastapi_client: TestClient):
        """The core gates its state-changing actions on is_post, so the route
        must report the real HTTP method (GHSA-f6c7-fpxc-7r63)."""
        outcome = BorrowRedirect("/some/target")
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core:
            fastapi_client.get("/books/OL1M/x/borrow", follow_redirects=False)

        assert mock_core.call_args.kwargs["is_post"] is False

    @pytest.mark.parametrize(
        "error",
        [
            httpx2.ReadTimeout("timed out"),
            httpx2.ConnectError("refused"),
            httpx2.HTTPStatusError("503", request=httpx2.Request("POST", "https://archive.org"), response=httpx2.Response(503)),
        ],
    )
    def test_an_archive_org_failure_is_a_flash_message_not_a_500(self, fastapi_client: TestClient, error):
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", side_effect=error):
            response = fastapi_client.get("/books/OL1M/x/borrow", follow_redirects=False)

        assert response.status_code == 303
        assert response.headers["location"] == "/books/OL1M"
        [flash] = json.loads(unquote(response.cookies["flash"]))
        assert flash["type"] == "error"

    def test_an_archive_org_failure_on_the_ia_form_post_is_a_flash_message(self, fastapi_client: TestClient):
        """The read/borrow buttons post to /borrow/ia/<ocaid>, which runs the borrow in-process."""
        with (
            patch("openlibrary.fastapi.borrow._resolve_ocaid_to_olid", return_value="OL1M"),
            patch("openlibrary.fastapi.borrow.handle_borrow_async", side_effect=httpx2.ReadTimeout("timed out")),
        ):
            response = fastapi_client.post("/borrow/ia/someocaid", data={"action": "borrow"}, follow_redirects=False)

        assert response.status_code == 303
        assert response.headers["location"] == "/books/OL1M"

    def test_post_tells_the_core_it_is_a_post(self, fastapi_client: TestClient):
        outcome = BorrowRedirect("/some/target")
        with patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core:
            fastapi_client.post("/books/OL1M/x/borrow", data={"action": "return"}, follow_redirects=False)

        assert mock_core.call_args.kwargs["is_post"] is True


class TestCheckoutWithOcaidRoute:
    def test_get_unresolvable_ocaid_returns_404(self, fastapi_client: TestClient):
        with patch("openlibrary.fastapi.borrow._resolve_ocaid_to_olid", return_value=None):
            response = fastapi_client.get("/borrow/ia/nonexistent", follow_redirects=False)

        assert response.status_code == 404

    def test_get_redirects_to_canonical_borrow_url_with_query_preserved(self, fastapi_client: TestClient):
        with patch("openlibrary.fastapi.borrow._resolve_ocaid_to_olid", return_value="OL1M"):
            response = fastapi_client.get("/borrow/ia/someocaid?action=read", follow_redirects=False)

        assert response.status_code == 303
        assert response.headers["location"] == "/books/OL1M/x/borrow?action=read"

    def test_get_redirect_with_no_query_omits_question_mark(self, fastapi_client: TestClient):
        with patch("openlibrary.fastapi.borrow._resolve_ocaid_to_olid", return_value="OL1M"):
            response = fastapi_client.get("/borrow/ia/someocaid", follow_redirects=False)

        assert response.headers["location"] == "/books/OL1M/x/borrow"

    def test_post_unresolvable_ocaid_returns_404(self, fastapi_client: TestClient):
        with patch("openlibrary.fastapi.borrow._resolve_ocaid_to_olid", return_value=None):
            response = fastapi_client.post("/borrow/ia/nonexistent", follow_redirects=False)

        assert response.status_code == 404

    def test_post_delegates_to_the_canonical_borrow_route(self, fastapi_client: TestClient):
        """POST forwards in-process to borrow() (unlike GET, which redirects
        the browser instead) -- same outcome/flash/cookie handling, just
        resolved from an ocaid instead of an olid+slug in the URL."""
        outcome = BorrowRedirect("/some/target", flash=("success", "Returned!"))
        with (
            patch("openlibrary.fastapi.borrow._resolve_ocaid_to_olid", return_value="OL1M"),
            patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core,
        ):
            response = fastapi_client.post("/borrow/ia/someocaid?action=return", follow_redirects=False)

        assert response.status_code == 303
        assert response.headers["location"] == "/some/target"
        called_key = mock_core.call_args.args[0]
        assert called_key == "/books/OL1M"

    def test_post_body_action_is_honored(self, fastapi_client: TestClient):
        """ReturnForm posts action=return in the body to /borrow/ia/<ocaid>
        -- must be forwarded, not fall back to action=borrow (issue #13817)."""
        outcome = BorrowRedirect("/books/OL1M/Some_Title")
        with (
            patch("openlibrary.fastapi.borrow._resolve_ocaid_to_olid", return_value="OL1M"),
            patch("openlibrary.fastapi.borrow.handle_borrow_async", return_value=outcome) as mock_core,
        ):
            response = fastapi_client.post(
                "/borrow/ia/someocaid",
                data={"action": "return", "redirect": "/books/OL1M/Some_Title"},
                follow_redirects=False,
            )

        assert response.status_code == 303
        params = mock_core.call_args.args[1]
        assert params.action == "return"
        assert params.redirect == "/books/OL1M/Some_Title"


class TestResolveOcaidToOlid:
    @pytest.fixture
    def fake_site(self):
        docs = {}

        class FakeSite:
            def get(self, key):
                return docs.get(key)

        # FakeSite implements only the get() the resolver uses.
        token = site.set(cast(Site, FakeSite()))
        yield docs
        site.reset(token)

    def test_redirect_resolves_to_the_edition_olid(self, fake_site):
        fake_site["/books/ia:foo00bar"] = SimpleNamespace(location="/books/OL1M")
        fake_site["/books/OL1M"] = SimpleNamespace(key="/books/OL1M")

        assert _resolve_ocaid_to_olid("foo00bar") == "OL1M"

    def test_a_redirect_to_a_missing_edition_is_none(self, fake_site):
        fake_site["/books/ia:foo00bar"] = SimpleNamespace(location="/books/OL1M")

        assert _resolve_ocaid_to_olid("foo00bar") is None

    def test_unknown_item_is_none(self, fake_site):
        assert _resolve_ocaid_to_olid("foo00bar") is None

    def test_ia_item_without_an_ol_edition_is_none(self, fake_site):
        """IAMiddleware answers /books/ia:<id> for an item with no OL edition with
        a placeholder /type/edition, which has no location to follow."""
        fake_site["/books/ia:foo00bar"] = SimpleNamespace(location=None)

        assert _resolve_ocaid_to_olid("foo00bar") is None
