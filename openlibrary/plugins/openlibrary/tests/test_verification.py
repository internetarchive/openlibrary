"""Tests for human verification challenge functionality."""

import pytest
import web

from infogami import config
from openlibrary.accounts import model
from openlibrary.accounts.model import generate_login_code_for_user
from openlibrary.plugins.openlibrary.processors import CookieValidationProcessor
from openlibrary.utils.request_context import RequestContextVars, req_context


class FakeSeeOther(Exception):
    """Stand-in for web.seeother() so tests can inspect the redirect URL."""

    def __init__(self, url):
        self.url = url


class TestCookieValidationProcessor:
    """Tests for the CookieValidationProcessor global processor."""

    @pytest.fixture(autouse=True)
    def cookie_processor(self, monkeypatch):
        ctx = web.storage()
        ctx.env = {"REQUEST_URI": "/books/OL1M"}
        ctx.path = "/books/OL1M"
        ctx.home = "http://localhost"
        monkeypatch.setattr(web, "ctx", ctx)
        monkeypatch.setattr(web.webapi, "ctx", ctx)
        monkeypatch.setattr(config, "infobase", web.storage(secret_key="test-secret-key"), raising=False)
        monkeypatch.setattr(config, "login_cookie_name", "session", raising=False)
        self._req_context_token = req_context.set(
            RequestContextVars(
                x_forwarded_for=None,
                user_agent="pytest-agent",
                lang="en",
                solr_editions=True,
                print_disabled=False,
                sfw=False,
                is_recognized_bot=False,
                is_bot=False,
            )
        )
        self.processor = CookieValidationProcessor()
        yield
        req_context.reset(self._req_context_token)

    def _make_handler(self):
        called = []

        def handler():
            called.append(True)
            return "ok"

        return handler, called

    def test_no_cookies_calls_handler(self, monkeypatch):
        monkeypatch.setattr(web, "cookies", dict)
        handler, called = self._make_handler()
        result = self.processor(handler)
        assert result == "ok"
        assert called

    def test_valid_vf_cookie_calls_handler(self, monkeypatch):
        valid_cookie = model.create_verification_cookie_value()
        monkeypatch.setattr(web, "cookies", lambda: {"vf": valid_cookie})
        handler, called = self._make_handler()
        result = self.processor(handler)
        assert result == "ok"
        assert called

    def test_invalid_vf_cookie_clears_and_rechallenges(self, monkeypatch):
        """Fail open: clear the bad cookie host-only and redirect to the challenge, not 403."""
        cleared = []
        monkeypatch.setattr(web, "cookies", lambda: {"vf": "spoofed_value"})
        monkeypatch.setattr(web, "setcookie", lambda *a, **kw: cleared.append((a, kw)))
        monkeypatch.setattr(web, "seeother", FakeSeeOther)
        handler, called = self._make_handler()
        with pytest.raises(FakeSeeOther) as exc_info:
            self.processor(handler)
        assert not called
        assert "/verify_human" in exc_info.value.url
        # The bad cookie was purged host-only (no Domain), the scope it was set at.
        assert cleared
        assert cleared[0][0][0] == "vf"
        assert cleared[0][1].get("domain") is None

    def test_stale_vf_with_valid_session_passes_through(self, monkeypatch):
        """A valid session is proof of humanity: a logged-in patron whose vf went stale
        (e.g. a key rotation) is let through, not re-challenged."""
        valid_session = generate_login_code_for_user("testuser")
        monkeypatch.setattr(web, "cookies", lambda: {"vf": "stale_or_rotated", "session": valid_session})
        handler, called = self._make_handler()
        result = self.processor(handler)
        assert result == "ok"
        assert called

    def test_forged_vf_with_unknown_session_rechallenges(self, monkeypatch):
        """An unknown-format session must not launder a forged vf into a pass: only a
        genuine signed /people/ session overrides a failing vf."""
        cleared = []
        monkeypatch.setattr(web, "cookies", lambda: {"vf": "spoofed_value", "session": "some-other-format-token"})
        monkeypatch.setattr(web, "setcookie", lambda *a, **kw: cleared.append((a, kw)))
        monkeypatch.setattr(web, "seeother", FakeSeeOther)
        handler, called = self._make_handler()
        with pytest.raises(FakeSeeOther) as exc_info:
            self.processor(handler)
        assert not called
        assert "/verify_human" in exc_info.value.url
        assert cleared
        assert cleared[0][0][0] == "vf"

    def test_invalid_vf_cookie_on_verify_human_passes_through(self, monkeypatch):
        web.ctx.path = "/verify_human"
        monkeypatch.setattr(web, "cookies", lambda: {"vf": "spoofed_value"})
        handler, called = self._make_handler()
        result = self.processor(handler)
        assert result == "ok"
        assert called

    def test_nginx_header_redirects(self, monkeypatch):
        web.ctx.env["HTTP_X_OL_VERIFY_HUMAN"] = "1"
        monkeypatch.setattr(web, "cookies", dict)
        monkeypatch.setattr(web, "seeother", FakeSeeOther)
        handler, called = self._make_handler()
        with pytest.raises(FakeSeeOther) as exc_info:
            self.processor(handler)
        assert not called
        assert "/verify_human" in exc_info.value.url

    def test_nginx_header_on_verify_human_passes_through(self, monkeypatch):
        web.ctx.path = "/verify_human"
        web.ctx.env["HTTP_X_OL_VERIFY_HUMAN"] = "1"
        monkeypatch.setattr(web, "cookies", dict)
        handler, called = self._make_handler()
        result = self.processor(handler)
        assert result == "ok"
        assert called

    def test_valid_session_cookie_calls_handler(self, monkeypatch):
        valid_session = generate_login_code_for_user("testuser")
        monkeypatch.setattr(web, "cookies", lambda: {"session": valid_session})
        handler, called = self._make_handler()
        result = self.processor(handler)
        assert result == "ok"
        assert called

    def test_invalid_session_cookie_clears_and_rechallenges(self, monkeypatch):
        """Fail open: an unverifiable session cookie is cleared and re-challenged, not 403."""
        cleared = []
        monkeypatch.setattr(
            web,
            "cookies",
            lambda: {"session": "/people/hacker,2024-01-01T00:00:00,forgedsig"},
        )
        monkeypatch.setattr(web, "setcookie", lambda *a, **kw: cleared.append((a, kw)))
        monkeypatch.setattr(web, "seeother", FakeSeeOther)
        handler, called = self._make_handler()
        with pytest.raises(FakeSeeOther) as exc_info:
            self.processor(handler)
        assert not called
        assert "/verify_human" in exc_info.value.url
        assert cleared
        assert cleared[0][0][0] == "session"
        assert cleared[0][1].get("domain") is None

    def test_cookies_on_verify_human_always_pass_through(self, monkeypatch):
        web.ctx.path = "/verify_human"
        monkeypatch.setattr(
            web,
            "cookies",
            lambda: {
                "vf": "spoofed_value",
                "session": "/people/hacker,2024-01-01T00:00:00,forgedsig",
            },
        )
        handler, called = self._make_handler()
        result = self.processor(handler)
        assert result == "ok"
        assert called

    def test_unknown_format_session_cookie_rechallenges(self, monkeypatch):
        """An unknown-format (unsigned/junk) ``session`` cookie must NOT clear the human
        check: ``verify_session_cookie`` passes unknown formats so OL doesn't invalidate
        foreign cookies, but that leniency can't be allowed to launder a junk
        ``session=<anything>`` past the bot gate. Only a signed ``/people/...`` session
        qualifies. Fail open: clear and re-challenge, not 403."""
        cleared = []
        monkeypatch.setattr(web, "cookies", lambda: {"session": "some-other-format-token"})
        monkeypatch.setattr(web, "setcookie", lambda *a, **kw: cleared.append((a, kw)))
        monkeypatch.setattr(web, "seeother", FakeSeeOther)
        handler, called = self._make_handler()
        with pytest.raises(FakeSeeOther) as exc_info:
            self.processor(handler)
        assert not called
        assert "/verify_human" in exc_info.value.url
        assert cleared
        assert cleared[0][0][0] == "session"


class TestCheckHumanCookies:
    """Unit tests for ``check_human_cookies`` itself (no processor/redirect machinery)."""

    @pytest.fixture(autouse=True)
    def _cfg(self, monkeypatch):
        monkeypatch.setattr(config, "infobase", web.storage(secret_key="test-secret-key"), raising=False)
        monkeypatch.setattr(config, "login_cookie_name", "session", raising=False)

    def test_junk_session_no_vf_not_verified(self):
        """A junk/unsigned ``session`` with no ``vf`` must not clear the challenge."""
        result = model.check_human_cookies({"session": "junk-not-a-real-session"})
        assert result.verified is False
        assert result.spoofed == "session"

    def test_forged_people_session_no_vf_not_verified(self):
        """A ``/people/...``-shaped session with a bad signature is spoofed, not verified."""
        result = model.check_human_cookies({"session": "/people/hacker,2024-01-01T00:00:00,forgedsig"})
        assert result.verified is False
        assert result.spoofed == "session"

    def test_signed_people_session_no_vf_verified(self):
        """A genuine signed ``/people/...`` session still clears the challenge (fail-open
        intent preserved: legit logged-in patrons are never locked out)."""
        valid_session = generate_login_code_for_user("testuser")
        result = model.check_human_cookies({"session": valid_session})
        assert result.verified is True
        assert result.spoofed is None
