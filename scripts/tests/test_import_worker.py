"""ImportBot's worker without a database. Claiming and whole runs are tested against Postgres in
openlibrary/tests/core/test_import_queue.py."""

import httpx
import pytest
from pydantic import SecretStr

from openlibrary.core.import_queue import QueuedItem
from scripts import import_worker
from scripts.import_worker import CircuitBreaker, ImportClient, LoginFailed, LoginRequired, Result, RetryLater, RetryTracker, parse_response


async def _no_sleep(seconds):
    pass


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def response(status: int, **kwargs) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("POST", "http://ol.test/api/import"), **kwargs)


class TestParseResponse:
    @pytest.mark.parametrize(
        ("resp", "expected"),
        [
            (response(200, json={"success": True, "edition": {"key": "/books/OL1M", "status": "created"}}), Result("created", ol_key="/books/OL1M")),
            (response(200, json={"success": True, "edition": {"key": "/books/OL1M", "status": "matched"}}), Result("matched", ol_key="/books/OL1M")),
            (response(400, json={"success": False, "error_code": "invalid-value", "error": "..."}), Result("failed", error="invalid-value")),
            (response(200, json={"success": False}), Result("failed", error="unknown-error")),
            (response(200, json={"success": True, "edition": {}}), Result("failed", error="unknown-error")),
            (response(200, json=["not", "an", "object"]), Result("failed", error="unknown-error")),
            (response(200, text="<html>"), Result("failed", error="internal-error")),
            (response(404, text="Not Found"), Result("failed", error="internal-error")),
        ],
    )
    def test_results(self, resp, expected):
        assert parse_response(resp) == expected

    @pytest.mark.parametrize("status", [401, 403])
    def test_refused_account(self, status):
        with pytest.raises(LoginRequired):
            parse_response(response(status))

    @pytest.mark.parametrize(
        ("status", "reason", "counts"), [(500, "internal-error", True), (502, "http-502", False), (503, "http-503", False), (429, "http-429", False)]
    )
    def test_retry_later(self, status, reason, counts):
        with pytest.raises(RetryLater) as raised:
            parse_response(response(status, text="oops"))
        assert (raised.value.reason, raised.value.counts, raised.value.retry_after) == (reason, counts, None)

    def test_retry_after(self):
        with pytest.raises(RetryLater) as raised:
            parse_response(response(429, headers={"Retry-After": "120"}))
        assert raised.value.retry_after == 120
        with pytest.raises(RetryLater) as raised:
            parse_response(response(503, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        assert raised.value.retry_after is None


class TestCircuitBreaker:
    def test_opens_after_failures_of_several_items(self):
        clock = Clock()
        breaker = CircuitBreaker(threshold=5, min_items=3, pause=30, clock=clock)
        assert [breaker.record_failure(item_id) for item_id in (1, 2, 3, 1)] == [True] * 4
        assert breaker.record_failure(2) is False
        assert not breaker.is_closed
        assert breaker.remaining() == 30

    def test_one_item_failing_over_and_over_doesnt_open_it(self):
        breaker = CircuitBreaker(threshold=5, min_items=3, clock=Clock())
        assert all(breaker.record_failure(7) for _ in range(10))
        assert breaker.is_closed

    def test_a_success_resets_the_count(self):
        breaker = CircuitBreaker(threshold=3, min_items=1, clock=Clock())
        breaker.record_failure(1)
        breaker.record_failure(2)
        breaker.record_success()
        assert breaker.record_failure(3) is True
        assert breaker.is_closed

    def test_failures_while_paused_dont_count_or_lengthen_the_pause(self):
        clock = Clock()
        breaker = CircuitBreaker(threshold=1, min_items=1, pause=30, clock=clock)
        breaker.record_failure(1)
        clock.now += 10
        assert breaker.record_failure(2) is False
        assert breaker.remaining() == 20

    def test_a_failed_test_after_the_pause_doubles_it_up_to_the_most(self):
        clock = Clock()
        breaker = CircuitBreaker(threshold=1, min_items=1, pause=30, max_pause=100, clock=clock)
        breaker.record_failure(1)
        pauses = []
        for _ in range(3):
            clock.now += breaker.remaining()
            assert breaker.remaining() == 0
            assert breaker.record_failure(1) is False
            pauses.append(breaker.remaining())
        assert pauses == [60, 100, 100]
        breaker.record_success()
        assert breaker.is_closed
        breaker.record_failure(1)
        assert breaker.remaining() == 30

    def test_retry_after_opens_it_for_that_long_up_to_the_most(self):
        breaker = CircuitBreaker(pause=30, max_pause=600, clock=Clock())
        assert breaker.record_failure(1, retry_after=120) is False
        assert breaker.remaining() == 120
        breaker = CircuitBreaker(pause=30, max_pause=600, clock=Clock())
        breaker.record_failure(1, retry_after=86400)
        assert breaker.remaining() == 600


class TestRetryTracker:
    def test_backs_off_then_gives_up(self):
        clock = Clock()
        retries = RetryTracker(max_attempts=4, base_delay=10, clock=clock)
        delays = []
        for _ in range(3):
            assert retries.record_failure(5) is False
            assert retries.waiting() == [5]
            delays.append(retries.next_ready_in())
            clock.now += delays[-1]
            assert retries.waiting() == []
        assert delays == [10, 20, 40]
        assert retries.record_failure(5) is True
        assert retries.items() == []

    def test_failures_that_dont_count_give_up_only_after_max_tries(self):
        clock = Clock()
        retries = RetryTracker(max_attempts=2, max_tries=12, base_delay=10, max_delay=600, clock=clock)
        delays = []
        for _ in range(11):
            assert retries.record_failure(5, counts=False) is False
            delays.append(retries.next_ready_in())
            clock.now += delays[-1]
        assert retries.record_failure(5, counts=False) is True
        assert delays[:7] == [10, 20, 40, 80, 160, 320, 600]
        assert sum(delays) > 3600

    def test_keep_only(self):
        retries = RetryTracker(clock=Clock())
        for item_id in (1, 2, 3):
            retries.record_failure(item_id)
        retries.keep_only([2])
        assert retries.items() == [2]

    def test_delay_is_capped(self):
        clock = Clock()
        retries = RetryTracker(max_attempts=20, base_delay=10, max_delay=60, clock=clock)
        for _ in range(10):
            retries.record_failure(1)
        assert retries.next_ready_in() == 60

    def test_forget(self):
        retries = RetryTracker(clock=Clock())
        retries.record_failure(1)
        retries.forget(1)
        assert retries.next_ready_in() is None


class TestImportClient:
    async def client(self, handler) -> ImportClient:
        return ImportClient(httpx.AsyncClient(base_url="http://ol.test", transport=httpx.MockTransport(handler)), "bot@example.com", "secret")

    @pytest.mark.asyncio
    async def test_login_sends_the_password_in_the_body(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(303, headers={"Set-Cookie": "session=abc; Path=/", "Location": "/"})

        client = await self.client(handler)
        await client.login()
        assert seen[0].url.query == b""
        assert b"password=secret" in seen[0].content

    @pytest.mark.asyncio
    async def test_login_without_a_session_cookie_fails(self):
        client = await self.client(lambda request: httpx.Response(200, text="<form>wrong password</form>"))
        with pytest.raises(LoginFailed):
            await client.login()

    @pytest.mark.asyncio
    async def test_logging_in_again_doesnt_keep_the_old_session(self):
        answers = iter([httpx.Response(303, headers={"Set-Cookie": "session=old; Path=/"}), httpx.Response(200, text="<form>")])
        client = await self.client(lambda request: next(answers))
        await client.login()
        with pytest.raises(LoginFailed):
            await client.login()

    @pytest.mark.asyncio
    async def test_login_waits_out_a_site_thats_down(self, monkeypatch):
        monkeypatch.setattr(import_worker.asyncio, "sleep", _no_sleep)
        answers = iter([httpx.ConnectError("refused"), httpx.Response(502), httpx.Response(303, headers={"Set-Cookie": "session=s; Path=/"})])

        def handler(request):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        client = await self.client(handler)
        await client.login(tries=3)
        with pytest.raises(RetryLater):
            await (await self.client(lambda request: httpx.Response(503))).login(tries=2)

    @pytest.mark.asyncio
    async def test_a_network_error_logging_in_again_is_retried_later(self):
        def handler(request):
            if request.url.path == "/account/login":
                raise httpx.ConnectError("refused")
            return httpx.Response(403)

        client = await self.client(handler)
        with pytest.raises(RetryLater) as raised:
            await client.import_item(QueuedItem(id=1, batch_id=1, ia_id=None, data="{}"))
        assert (raised.value.reason, raised.value.counts) == ("connection-error", False)

    @pytest.mark.asyncio
    async def test_posts_a_record_or_an_archive_identifier(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"success": True, "edition": {"key": "/books/OL1M", "status": "found"}})

        client = await self.client(handler)
        await client.import_item(QueuedItem(id=1, batch_id=1, ia_id="isbn:1", data='{"title": "T"}'))
        await client.import_item(QueuedItem(id=2, batch_id=1, ia_id="foo00bar", data=None))
        assert (seen[0].url.path, seen[0].headers["Content-Type"], seen[0].content) == ("/api/import", "application/json", b'{"title": "T"}')
        assert (seen[1].url.path, seen[1].content) == ("/api/import/ia", b"identifier=foo00bar&require_marc=false")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "reason", "counts"), [(httpx.ReadTimeout("slow"), "timeout", True), (httpx.ConnectError("refused"), "connection-error", False)]
    )
    async def test_network_errors(self, error, reason, counts):
        def handler(request):
            raise error

        client = await self.client(handler)
        with pytest.raises(RetryLater) as raised:
            await client.import_item(QueuedItem(id=1, batch_id=1, ia_id=None, data="{}"))
        assert (raised.value.reason, raised.value.counts) == (reason, counts)


class TestGetCredentials:
    @pytest.fixture
    def settings(self, monkeypatch):
        class Settings:
            importbot_username = None
            importbot_password = None

        monkeypatch.setattr(import_worker, "get_settings", Settings)
        monkeypatch.delenv("OPENLIBRARY_RCFILE", raising=False)
        monkeypatch.setattr(import_worker, "get_ol_env", lambda: type("Env", (), {"LOCAL_DEV": False}))
        return Settings

    def test_from_settings(self, settings):
        settings.importbot_username = SecretStr("bot")
        settings.importbot_password = SecretStr("pw")
        assert import_worker.get_credentials("https://openlibrary.org") == ("bot", "pw")

    def test_from_rcfile(self, settings, monkeypatch, tmp_path):
        rcfile = tmp_path / "olrc"
        rcfile.write_text("[openlibrary.org]\nusername = rcbot\npassword = rcpw\n")
        monkeypatch.setenv("OPENLIBRARY_RCFILE", str(rcfile))
        assert import_worker.get_credentials("https://openlibrary.org") == ("rcbot", "rcpw")

    def test_none(self, settings):
        with pytest.raises(LoginFailed):
            import_worker.get_credentials("https://openlibrary.org")
