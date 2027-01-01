"""New script to handle solr updates.

Author: Anand Chitipothu

Changes:
2013-02-25: First version
2018-02-11: Use newer config method
"""

import asyncio
import datetime as dt
import itertools
import logging
import re
import socket
from collections import deque
from collections.abc import Iterable
from pathlib import Path

import aiofiles
import httpx2

import infogami
from infogami import config
from openlibrary.config import load_config
from openlibrary.solr import update
from openlibrary.solr.utils import get_solr_next
from openlibrary.utils.open_syllabus_project import set_osp_dump_location
from openlibrary.utils.retry import MaxRetriesExceeded
from openlibrary.utils.sentry import init_sentry
from openlibrary.utils.shutdown import setup_graceful_shutdown
from scripts.solr_updater.transaction_log import (
    ForceUpdates,
    TransactionLog,
    TransactionsOffset,
    find_force_update_seq_at,
    find_transaction_id_at,
    get_latest_transaction_id,
)

logger = logging.getLogger("openlibrary.solr-updater")

SOLR_RETRY_MAX_DELAY = 60

# FIXME: Some kind of hack introduced to work around DB connectivity issue
args: dict = {}
setup_graceful_shutdown()


async def update_keys(keys: Iterable[str]):
    # FIXME: Some kind of hack introduced to work around DB connectivity issue
    logger.debug("Args: %s" % str(args))
    update.load_configs(args["ol_url"], args["ol_config"], "default")

    keys = [k for k in keys if update.can_update_key(k)]
    if not keys:
        return 0

    count = 0
    for chunk in itertools.batched(keys, 100, strict=False):
        count += len(chunk)
        await update.update_keys(list(chunk), commit=False, raise_on_solr_failure=True)

        # Caches should not persist between different calls to update_keys!
        update.data_provider.clear_cache()

    if count:
        logger.info("updated %d documents", count)

    return count


async def index_batch_with_retry(keys: Iterable[str]) -> int:
    """Index ``keys``, waiting out a Solr outage, so the caller only saves its offset once Solr has them."""
    keys = list(keys)
    delay = 5
    while True:
        try:
            return await update_keys(keys)
        except MaxRetriesExceeded as e:
            # Re-sending chunks Solr already accepted is harmless: indexing a document again gives the same result.
            logger.warning("Solr won't accept updates (%s); trying the batch again in %ds", e.last_exception, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, SOLR_RETRY_MAX_DELAY)


async def main(
    ol_config: str,
    osp_dump: Path | None = None,
    debugger: bool = False,
    state_file: str = "solr-update.transactions-offset.json",
    exclude_edits_containing: str | None = None,
    ol_url="http://openlibrary.org/",  # Has side effects, is read globally
    socket_timeout: int = 10,
    initial_state: str | None = None,
    once: bool = False,
):
    """
    Useful environment variables:
    - OL_SOLR_BASE_URL: Override the Solr base URL
    - OL_SOLR_NEXT: Set to true if running with next version of Solr/schema

    :param debugger: Wait for a debugger to attach before beginning
    :param exclude_edits_containing: Don't index edits whose record contains this text
    :param solr_url: If wanting to override what's in the config file
    :param state_file: The file the offset is saved in, as JSON. To set where to start, write a UTC date or datetime,
        or an old Infobase log offset (``2026-11-03:1234``) for its day, to it instead.
    :param initial_state: Where to start if there's no state file, in the same formats. Defaults to the beginning of today.
    :param once: Exit once every waiting edit is indexed, instead of waiting for more
    """
    FORMAT = "%(asctime)-15s %(levelname)s %(message)s"
    logging.basicConfig(level=logging.INFO, format=FORMAT)
    logger.info("BEGIN solr_updater")

    if debugger:
        import debugpy  # noqa: T100

        logger.info("Enabling debugger attachment (attach if it hangs here)")
        debugpy.listen(address=("0.0.0.0", 3000))  # noqa: T100
        logger.info("Waiting for debugger to attach...")
        debugpy.wait_for_client()  # noqa: T100
        logger.info("Debugger attached to port 3000")

    # Sometimes archive.org requests blocks forever.
    # Setting a timeout will make the request fail instead of waiting forever.
    socket.setdefaulttimeout(socket_timeout)

    set_osp_dump_location(osp_dump)

    logger.info("loading config from %s", ol_config)
    load_config(ol_config)
    init_sentry(getattr(infogami.config, "sentry", {}))

    status_secret = config.get("solr_updater_status_secret")
    if not status_secret:
        logger.warning("solr_updater_status_secret is not set; the Solr updater will not publish its progress")
    await run_from_transactions(Path(state_file), initial_state, exclude_edits_containing, ol_url, status_secret, once=once)


async def write_state(path: str | Path, value: str) -> None:
    async with aiofiles.open(path, "w") as f:
        await f.write(value)


async def save_transactions_offset(path: Path, offset: TransactionsOffset) -> None:
    await write_state(path, offset.model_dump_json())


def parse_initial_state(initial_state: str) -> dt.datetime:
    """Parse a point in time (UTC) from ``2026-11-03``, ``2026-11-03T10:00``, or an Infobase log offset ``2026-11-03:1234``."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}:\d+", initial_state):
        initial_state = initial_state.split(":", maxsplit=1)[0]
    return dt.datetime.fromisoformat(initial_state)


def find_transactions_start(transactions_offset_file: Path, initial_state: str | None) -> TransactionsOffset | dt.datetime:
    """Find where to start: the saved offset, or a point in time (UTC) to look one up.

    In order: the saved offset, or a start point written to the offset file by hand (as the
    Solr reindex and restore steps do); ``initial_state``; or the beginning of today.
    """
    if transactions_offset_file.exists():
        if (saved := transactions_offset_file.read_text().strip()).startswith("{"):
            return TransactionsOffset.model_validate_json(saved)
        logger.info("Starting from %s, written to %s", saved, transactions_offset_file)
        return parse_initial_state(saved)
    if initial_state:
        return parse_initial_state(initial_state)
    logger.error("State file %s is not found. Reading transactions from the beginning of today", transactions_offset_file)
    return dt.datetime.combine(dt.datetime.now(dt.UTC).date(), dt.time())


BACKLOG_TREND_WINDOW = dt.timedelta(minutes=15)


class BacklogTrend:
    """How fast the backlog of unindexed transactions shrinks, net of new edits, over the last 15 minutes."""

    def __init__(self) -> None:
        self.samples: deque[tuple[dt.datetime, int]] = deque()

    def add(self, at: dt.datetime, backlog: int) -> float | None:
        """Record the backlog; return how many transactions a second it shrank (negative if it grew), or None until 5 minutes are recorded."""
        self.samples.append((at, backlog))
        while at - self.samples[0][0] > BACKLOG_TREND_WINDOW:
            self.samples.popleft()
        oldest_at, oldest_backlog = self.samples[0]
        if at - oldest_at < BACKLOG_TREND_WINDOW / 3:
            return None
        return (oldest_backlog - backlog) / (at - oldest_at).total_seconds()


async def post_status(ol_url: str, secret: str, progress: dict) -> None:
    """Send progress to Open Library, which keeps it in Valkey because the updater can't reach it."""
    url = f"{ol_url.rstrip('/')}/search/status.json"
    try:
        response = await asyncio.to_thread(httpx2.post, url, headers={"Authorization": f"Bearer {secret}"}, json=progress, timeout=10, follow_redirects=True)
        response.raise_for_status()
    except httpx2.HTTPError:
        logger.warning("Could not publish search status to %s; retrying with the next batch", url, exc_info=True)


async def run_from_transactions(
    transactions_offset_file: Path,
    initial_state: str | None,
    exclude_edits_containing: str | None,
    ol_url: str,
    status_secret: str | None,
    *,
    once: bool = False,
) -> None:
    """Index keys from the ``transaction`` table, saving the offset in ``transactions_offset_file``.

    Runs forever, or with ``once`` until it has caught up.
    """
    start = find_transactions_start(transactions_offset_file, initial_state)
    if isinstance(start, dt.datetime):
        start = TransactionsOffset(transaction=await find_transaction_id_at(start), force_update=await find_force_update_seq_at(start))
    logger.info("Reading transactions after id %s and admin force-updates after %s", start.transaction, start.force_update)

    log = TransactionLog(start.transaction, exclude=exclude_edits_containing)
    force_updates = ForceUpdates(start.force_update)
    backlog_trend = BacklogTrend()
    while True:
        forced = await force_updates.read()
        keys, count = await log.read()
        await index_batch_with_retry([*forced, *keys])
        latest_transaction = await get_latest_transaction_id()
        offset = TransactionsOffset(
            transaction=log.offset,
            force_update=force_updates.last_seq,
            indexed_through=await log.find_read_through(),
            latest_transaction=latest_transaction,
        )
        await save_transactions_offset(transactions_offset_file, offset)
        now = dt.datetime.now(dt.UTC)
        backlog_shrink_rate = backlog_trend.add(now, latest_transaction - log.offset)
        if not get_solr_next() and status_secret:
            await post_status(
                ol_url,
                status_secret,
                {**offset.model_dump(mode="json"), "updated_at": now.isoformat(), "backlog_shrink_rate": backlog_shrink_rate},
            )

        if count:
            lag = dt.datetime.now(dt.UTC).replace(tzinfo=None) - log.last_created_at if log.last_created_at else None
            logger.info("Indexed %d transactions, %s behind; offset %s, waiting on %s", count, lag, log.offset, sorted(log.missing_ids))
        # Keep going while there's a backlog; otherwise wait for more edits.
        if count < log.batch_size and not forced:
            if once:
                return
            await asyncio.sleep(5)


if __name__ == "__main__":
    from scripts.solr_builder.solr_builder.fn_to_cli import FnToCLI

    cli = FnToCLI(main)
    args = cli.args_dict()
    cli.run()
