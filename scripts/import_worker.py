#!/usr/bin/env python
"""ImportBot: imports the pending rows of the import queue through Open Library's import API.

Each of ``--concurrency`` copies of one loop claims a pending ``import_item`` row, posts it to the import API as
ImportBot's account, writes the result to the row and goes on to the next. See ``openlibrary/core/import_queue.py``
for how claiming keeps the copies, and other workers, off each other's rows.

    scripts/import_worker.py [--config FILE] [--concurrency 8] [--until-empty] [--max-seconds N]

It runs until SIGTERM or SIGINT, then finishes the imports under way, which take at most ``REQUEST_TIMEOUT`` seconds;
a second signal stops it at once, and the rows it held stay pending. With ``--until-empty`` it stops once nothing is
pending, and with ``--max-seconds`` after that long, for running it as a scheduled job.

Its account comes from ``OL_IMPORTBOT_USERNAME`` and ``OL_IMPORTBOT_PASSWORD``, the ``OPENLIBRARY_RCFILE`` file, or in
local dev the dev admin account; the site from ``servername`` in the config or ``OL_SERVERNAME``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import signal
import time
from collections import Counter
from collections.abc import Callable, Collection
from configparser import ConfigParser
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx
import psycopg

from openlibrary.config import load_config
from openlibrary.core import async_db, import_queue
from openlibrary.core.env import get_ol_env
from openlibrary.settings import get_settings
from openlibrary.utils.job_metrics import JobMetrics

if TYPE_CHECKING:
    from openlibrary.core.import_queue import QueuedItem

logger = logging.getLogger("openlibrary.importer")

USER_AGENT = "OpenLibraryImportBot (+https://github.com/internetarchive/openlibrary/blob/master/scripts/import_worker.py)"
REQUEST_TIMEOUT = httpx.Timeout(120, connect=10)
# Statuses that mean the request didn't reach the import code, or it asked us to slow down: worth retrying.
UNAVAILABLE_STATUSES = frozenset({408, 429, 502, 503, 504})
PROGRESS_EVERY = 100


@dataclass(frozen=True)
class Result:
    """The import API's answer for one item: what to write to its row."""

    status: str
    error: str | None = None
    ol_key: str | None = None


class RetryLater(Exception):
    """No answer about the item: the API was unreachable, overloaded or broke. Try the item again later."""

    def __init__(self, reason: str, *, counts: bool, retry_after: float | None = None):
        super().__init__(reason)
        self.reason = reason
        """The item's error code if it runs out of retries."""
        self.counts = counts
        """Whether the item may be the cause, so the failure uses up one of its attempts. A refused connection or a
        502 means the request never reached the import code: an outage never makes an item fail."""
        self.retry_after = retry_after


class LoginRequired(Exception):
    pass


class LoginFailed(Exception):
    pass


def parse_response(response: httpx.Response) -> Result:
    """Turn the import API's response into the item's result.

    :raises LoginRequired: on 401 or 403, which the API returns to a caller that isn't logged in as a bot
    :raises RetryLater: if the response says nothing about the item
    """
    code = response.status_code
    if code in (401, 403):
        raise LoginRequired(f"HTTP {code}")
    if code in UNAVAILABLE_STATUSES:
        raise RetryLater(f"http-{code}", counts=False, retry_after=_retry_after(response))
    if code >= 500:
        raise RetryLater("internal-error", counts=True)
    try:
        body = response.json()
    except ValueError:
        return Result("failed", error="internal-error")
    if not isinstance(body, dict):
        return Result("failed", error="unknown-error")
    if body.get("success") and isinstance(edition := body.get("edition"), dict) and edition.get("status"):
        return Result(edition["status"], ol_key=edition.get("key"))
    return Result("failed", error=body.get("error_code") or "unknown-error")


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(float(response.headers["Retry-After"]), 0.0)
    except KeyError, ValueError:
        return None


class ImportClient:
    """Posts items to the import API, logged in as ImportBot."""

    def __init__(self, http: httpx.AsyncClient, username: str, password: str):
        self._http = http
        self._username = username
        self._password = password
        self._login_lock = asyncio.Lock()
        self._logins = 0
        """How many times it has logged in; tells a caller whether someone logged in again since its request."""

    async def login(self, tries: int = 1, delay: float = 5) -> None:
        """:raises LoginFailed: if the site answers without a session, e.g. for a wrong password
        :raises RetryLater: if the site was unreachable or broken every time
        """
        self._http.cookies.clear()
        for attempt in range(1, tries + 1):
            try:
                response = await self._http.post("/account/login", data={"username": self._username, "password": self._password}, follow_redirects=False)
            except httpx.TransportError as e:
                problem = RetryLater("connection-error", counts=False)
                problem.__cause__ = e
            else:
                if response.status_code < 500:
                    break
                problem = RetryLater(f"http-{response.status_code}", counts=False)
            if attempt == tries:
                raise problem
            logger.warning("Logging in failed (%s); trying again in %.0f seconds", problem.reason, delay)
            await asyncio.sleep(delay)
        # Login answers 200 with the form again when it fails, and a redirect setting the session cookie when it works.
        if "session" not in self._http.cookies:
            raise LoginFailed(f"Logging in as {self._username} returned no session cookie (HTTP {response.status_code})")
        self._logins += 1

    async def _login_again(self, logins_before: int) -> None:
        async with self._login_lock:
            # Several loops can find the session expired at once; only the first logs in again.
            if self._logins == logins_before:
                logger.info("Session rejected; logging in again")
                await self.login()

    async def import_item(self, item: QueuedItem) -> Result:
        """:raises RetryLater: see ``parse_response``; also if the request timed out or couldn't connect
        :raises LoginFailed: if the API still refuses the account after logging in again
        """
        for attempt in range(2):
            logins_before = self._logins
            try:
                return parse_response(await self._post(item))
            except LoginRequired:
                if attempt:
                    raise LoginFailed(f"The import API refuses {self._username} even after logging in again; it must be a bot, an admin or in /usergroup/api")
            except httpx.TimeoutException as e:
                # The import may have been what took so long.
                raise RetryLater("timeout", counts=True) from e
            except httpx.TransportError as e:
                raise RetryLater("connection-error", counts=False) from e
            await self._login_again(logins_before)
        raise AssertionError("unreachable")

    async def _post(self, item: QueuedItem) -> httpx.Response:
        if item.data:
            # Production's import API wants the content type even for JSON.
            return await self._http.post("/api/import", content=item.data, headers={"Content-Type": "application/json"})
        return await self._http.post("/api/import/ia", data={"identifier": item.ia_id, "require_marc": "false"})


class CircuitBreaker:
    """Pauses all the loops while the import API seems to be down, so an outage doesn't use up items' retries.

    It opens after ``threshold`` failures in a row, with no success between them, of at least ``min_items``
    different items: one item failing again and again is that item's problem. It also opens for as long as a
    response's Retry-After asks. When the pause is over, loops try again: a success closes it, and a failure pauses
    them again for twice as long, up to ``max_pause`` seconds.
    """

    def __init__(self, threshold: int = 5, min_items: int = 3, pause: float = 30, max_pause: float = 600, clock: Callable[[], float] = time.monotonic):
        self.threshold = threshold
        self.min_items = min_items
        self.base_pause = pause
        self.max_pause = max_pause
        self._clock = clock
        self._failed_items: list[int] = []
        self._pause = pause
        self._open_until: float | None = None
        """When the pause ends; None while closed."""

    @property
    def is_closed(self) -> bool:
        return self._open_until is None

    def remaining(self) -> float:
        """Seconds until loops may try again: 0 when closed, or when paused long enough to test the API."""
        return 0.0 if self._open_until is None else max(self._open_until - self._clock(), 0.0)

    def record_success(self) -> None:
        if self._open_until is not None:
            logger.info("Import API is answering again")
        self._failed_items.clear()
        self._open_until = None
        self._pause = self.base_pause

    def record_failure(self, item_id: int, retry_after: float | None = None) -> bool:
        """Count a failed import; return whether it counts against the item.

        Failures while open don't, nor does the one that opens it.
        """
        if self._open_until is not None:
            # Imports that were under way when it opened still fail; only a test of the API after the pause counts.
            if not self.remaining():
                self._pause = min(self._pause * 2, self.max_pause)
                self._open(retry_after)
            return False
        self._failed_items.append(item_id)
        if retry_after is not None or (len(self._failed_items) >= self.threshold and len(set(self._failed_items)) >= self.min_items):
            self._open(retry_after)
            return False
        return True

    def _open(self, retry_after: float | None) -> None:
        pause = min(max(self._pause, retry_after or 0.0), self.max_pause)
        logger.warning("Import API looks unavailable; pausing imports for %.0f seconds", pause)
        self._open_until = self._clock() + pause
        self._failed_items.clear()


class RetryTracker:
    """When to try failed items again, and when to give up on them. Kept in memory: a restart starts afresh.

    An item gets ``max_attempts`` failures that may be its fault, and ``max_tries`` failures in all: a 502 usually
    means the site was down, but an item whose import kills the web worker gets one every time too. The wait
    between tries doubles from ``base_delay`` up to ``max_delay``; with the defaults, giving up on 502s takes an hour.
    """

    def __init__(self, max_attempts: int = 4, max_tries: int = 12, base_delay: float = 10, max_delay: float = 600, clock: Callable[[], float] = time.monotonic):
        self.max_attempts = max_attempts
        self.max_tries = max_tries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._clock = clock
        self._attempts: dict[int, int] = {}
        self._tries: dict[int, int] = {}
        self._not_before: dict[int, float] = {}

    def record_failure(self, item_id: int, counts: bool = True) -> bool:
        """Note that an import of the item failed; return True if the item has used up its attempts or tries.

        :param counts: whether the item may have caused the failure
        """
        attempts = self._attempts.get(item_id, 0) + counts
        tries = self._tries.get(item_id, 0) + 1
        if attempts >= self.max_attempts or tries >= self.max_tries:
            self.forget(item_id)
            return True
        self._attempts[item_id] = attempts
        self._tries[item_id] = tries
        self._not_before[item_id] = self._clock() + min(self.base_delay * 2 ** (tries - 1), self.max_delay)
        return False

    def forget(self, item_id: int) -> None:
        self._attempts.pop(item_id, None)
        self._tries.pop(item_id, None)
        self._not_before.pop(item_id, None)

    def keep_only(self, item_ids: Collection[int]) -> None:
        """Forget every item not among ``item_ids``, e.g. ones no longer pending."""
        for item_id in set(self._not_before) - set(item_ids):
            self.forget(item_id)

    def waiting(self) -> list[int]:
        """Items not to claim yet."""
        now = self._clock()
        return [item_id for item_id, not_before in self._not_before.items() if not_before > now]

    def items(self) -> list[int]:
        """Every item that failed and will be tried again."""
        return list(self._not_before)

    def next_ready_in(self) -> float | None:
        """Seconds until the next waiting item can be tried, or None if none is waiting."""
        if not self._not_before:
            return None
        return max(min(self._not_before.values()) - self._clock(), 0.0)


class ImportWorker:
    def __init__(
        self,
        client: ImportClient,
        metrics: JobMetrics,
        *,
        concurrency: int = 8,
        until_empty: bool = False,
        max_seconds: float = math.inf,
        poll_seconds: float = 30,
        breaker: CircuitBreaker | None = None,
        retries: RetryTracker | None = None,
    ):
        self.client = client
        self.metrics = metrics
        self.concurrency = concurrency
        self.until_empty = until_empty
        self.poll_seconds = poll_seconds
        self.breaker = breaker or CircuitBreaker()
        self.retries = retries or RetryTracker()
        self._deadline = time.monotonic() + max_seconds
        self._stop = asyncio.Event()
        self._results: Counter[str] = Counter()
        self._imported = 0

    def request_stop(self) -> None:
        if not self._stop.is_set():
            logger.info("Stopping once the imports under way finish")
            self._stop.set()

    async def run(self) -> None:
        reporter = asyncio.create_task(self._report_queue_regularly())
        try:
            async with asyncio.TaskGroup() as group:
                for _ in range(self.concurrency):
                    group.create_task(self._loop())
        finally:
            reporter.cancel()
            await asyncio.gather(reporter, return_exceptions=True)
        await self._report_queue()

    async def _loop(self) -> None:
        while not self._should_stop():
            if pause := self.breaker.remaining():
                await self._sleep(pause)
                continue
            try:
                found = await self._import_next()
            except psycopg.Error:
                logger.exception("Database error; trying again in %.0f seconds", self.poll_seconds)
                await self._sleep(self.poll_seconds)
                continue
            if not found:
                # A row waiting for a retry may have been paused, or imported by another worker, since.
                if waiting := self.retries.items():
                    self.retries.keep_only(await import_queue.pending_among(waiting))
                if self.until_empty and not self.retries.items():
                    return
                await self._sleep(min(self.poll_seconds, self.retries.next_ready_in() or math.inf))

    async def _import_next(self) -> bool:
        """Import the next pending row; return False if there was none to claim."""
        async with import_queue.claim(skip=self.retries.waiting()) as claimed:
            if claimed is None:
                return False
            item = claimed.item
            if item.id in self.retries.waiting():
                # Another loop gave it back to retry later after this claim's skip list was made. Leaving the
                # block without a result gives it back again.
                return True
            try:
                result = await self.client.import_item(item)
            except LoginFailed:
                raise
            except Exception as e:
                if not isinstance(e, RetryLater):
                    logger.exception("Unexpected error importing %s", item.label)
                    e = RetryLater("internal-error", counts=True)
                # Failures while the API looks down aren't the item's: they don't count toward giving up on it.
                gave_up = self.breaker.record_failure(item.id, e.retry_after) and self.retries.record_failure(item.id, e.counts)
                self.metrics.set("circuit_open", 0 if self.breaker.is_closed else 1)
                if not gave_up:
                    logger.warning("Importing %s failed (%s); will try again", item.label, e.reason)
                    self.metrics.inc("retries", reason=e.reason)
                    await claimed.release()
                    return True
                logger.warning("Importing %s failed (%s) too many times; giving up", item.label, e.reason)
                result = Result("failed", error=e.reason)
            else:
                self.breaker.record_success()
                self.metrics.set("circuit_open", 0)
            self.retries.forget(item.id)
            await claimed.finish(result.status, error=result.error, ol_key=result.ol_key)
        logger.debug("%s: %s %s", item.label, result.status, result.ol_key or result.error)
        self._count(result)
        return True

    def _count(self, result: Result) -> None:
        self.metrics.inc("items", status=result.status)
        self._results[result.status if result.status != "failed" else f"failed:{result.error}"] += 1
        self._imported += 1
        if self._imported % PROGRESS_EVERY == 0:
            logger.info("%d items done so far: %s", self._imported, " ".join(f"{k}={v}" for k, v in sorted(self._results.items())))

    def _should_stop(self) -> bool:
        if not self._stop.is_set() and time.monotonic() >= self._deadline:
            logger.info("Stopping after --max-seconds; the rest stay pending")
            self.metrics.summary(stopped="max_seconds")
            self._stop.set()
        return self._stop.is_set()

    async def _sleep(self, seconds: float) -> None:
        """Wait, but no longer than until a stop is requested or the deadline passes."""
        seconds = min(seconds, max(self._deadline - time.monotonic(), 0.0))
        with suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    async def _report_queue(self) -> None:
        try:
            stats = await import_queue.stats()
        except psycopg.Error:
            logger.warning("Couldn't read the queue's size", exc_info=True)
            return
        self.metrics.set("pending", stats.pending)
        self.metrics.set("oldest_pending_seconds", stats.oldest_pending_seconds)

    async def _report_queue_regularly(self) -> None:
        while True:
            await self._report_queue()
            await asyncio.sleep(60)


def get_credentials(servername: str) -> tuple[str, str]:
    settings = get_settings()
    if settings.importbot_username and settings.importbot_password:
        return settings.importbot_username.get_secret_value(), settings.importbot_password.get_secret_value()
    if rcfile := os.getenv("OPENLIBRARY_RCFILE"):
        config = ConfigParser()
        config.read(rcfile)
        section = urlsplit(servername).netloc
        return config.get(section, "username"), config.get(section, "password")
    if get_ol_env().LOCAL_DEV:
        return "openlibrary@example.com", "admin123"
    raise LoginFailed("No account for ImportBot: set OL_IMPORTBOT_USERNAME and OL_IMPORTBOT_PASSWORD")


async def run(args: argparse.Namespace, metrics: JobMetrics) -> None:
    servername = get_settings().servername
    if not servername:
        raise SystemExit("No site to import into: set servername in the config, or OL_SERVERNAME")
    # One connection for each loop, and one to report the queue's size.
    await async_db.init_pool(max_size=args.concurrency + 1)
    try:
        async with httpx.AsyncClient(base_url=servername, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT) as http:
            client = ImportClient(http, *get_credentials(servername))
            await client.login(tries=5)
            worker = ImportWorker(
                client, metrics, concurrency=args.concurrency, until_empty=args.until_empty, max_seconds=args.max_seconds, poll_seconds=args.poll_seconds
            )
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, _stop_handler(loop, worker))
            logger.info("Importing into %s with %d loops", servername, args.concurrency)
            await worker.run()
    finally:
        await async_db.close_pool()


def _stop_handler(loop: asyncio.AbstractEventLoop, worker: ImportWorker) -> Callable[[], None]:
    def handle() -> None:
        # A second signal gets the default handling, which stops the process at once.
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
        worker.metrics.summary(stopped="signal")
        worker.request_stop()

    return handle


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", help="Open Library's config file; without one, settings come from OL_* env vars")
    parser.add_argument("--concurrency", type=int, default=int(os.getenv("OL_IMPORT_CONCURRENCY", "8")), help="imports at once (default 8)")
    parser.add_argument("--until-empty", action="store_true", help="stop once nothing is pending")
    parser.add_argument("--max-seconds", type=float, default=math.inf, help="stop claiming rows after this long")
    parser.add_argument("--poll-seconds", type=float, default=30, help="wait between looks at an empty queue (default 30)")
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_config(args.config)
    with JobMetrics("importbot") as metrics:
        try:
            asyncio.run(run(args, metrics))
        except* (LoginFailed, RetryLater) as group:
            logger.error("Couldn't log in to import: %s", group.exceptions[0])
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
