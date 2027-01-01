#!/usr/bin/env python3
"""
As of 2022-12: Run on `ol-home0 cron container as

```
$ ssh -A ol-home0
$ docker exec -it -uopenlibrary openlibrary-cron-jobs-1 bash
$ PYTHONPATH="/openlibrary" python3 /openlibrary/scripts/promise_batch_imports.py [/olsystem/etc/openlibrary.yml [yyyy-mm-dd:*]]
```

The imports can be monitored for their statuses and rolled up / counted using this query on `ol-db1`:

```
=# select count(*) from import_item where batch_id in (select id from import_batch where name like 'bwb_daily_pallets_%');
```
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import io
import json
import logging
import os
from typing import Any
from urllib.parse import urlencode

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import httpx2
import ijson

from infogami import config  # noqa: F401 side effects may be needed
from openlibrary.config import load_config
from openlibrary.core.imports import Batch
from openlibrary.core.vendors import stage_bookworm_metadata_async
from openlibrary.plugins.upstream.utils import safeget
from openlibrary.utils.isbn import to_isbn_13
from openlibrary.utils.job_metrics import JobMetrics

logger = logging.getLogger("openlibrary.importer.promises")

# (connect, read) seconds. The read timeout applies to each chunk of a streamed download, not the whole file.
HTTP_TIMEOUT = httpx2.Timeout(None, connect=10, read=60)


class _ResponseStream(io.RawIOBase):
    """Bounded-memory file-like view of a streaming httpx2 response."""

    def __init__(self, response: httpx2.Response):
        self._chunks = response.iter_bytes(chunk_size=64 * 1024)
        self._buffer = b""

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buffer:
            try:
                self._buffer = next(self._chunks)
            except StopIteration:
                return 0
        n = min(len(b), len(self._buffer))
        b[:n] = self._buffer[:n]
        self._buffer = self._buffer[n:]
        return n


# A run of lookups that all fail means the Affiliate Server is down, not that the records are unknown.
MAX_CONSECUTIVE_LOOKUP_ERRORS = 20
PROGRESS_LOG_EVERY = 500

# The Affiliate Server answers high-priority lookups in batches of up to 10 per Amazon call, so a few concurrent
# lookups share a call instead of each waiting for its own.
MAX_CONCURRENT_LOOKUPS = 4

# Counters first bumped at the end of a pallet. A Workflow runs each pallet as its own process, all pushing the
# same series; starting each at 0 is what lets `increase()` see a new process instead of a larger total.
PALLET_COUNTERS = ("records", "pallets_done", "incomplete", "added", "already_present")


def format_date(date: str, only_year: bool) -> str:
    """
    Format date as "yyyy-mm-dd" or only "yyyy"

    :param date: Date in "yyyymmdd" format.
    """
    return date[:4] if only_year else f"{date[0:4]}-{date[4:6]}-{date[6:8]}"


def map_book_to_olbook(book, promise_id):
    def clean_null(val: str | None) -> str | None:
        if val in ("", "null", "null--"):
            return None
        return val

    asin = book.get("ASIN")
    asin_is_isbn_10 = asin and asin[0].isdigit()
    product_json = book.get("ProductJSON", {})
    publish_date = clean_null(product_json.get("PublicationDate"))
    title = product_json.get("Title")
    isbn = book.get("ISBN") or " "
    sku = book.get("BookSKUB") or book.get("BookSKU") or book.get("BookBarcode")
    if not sku:
        logger.info(f"No sku found for record: {product_json}")
        return None
    olbook = {
        "local_id": [f"urn:bwbsku:{sku.upper()}"],
        "identifiers": {
            **({"amazon": [asin]} if asin and not asin_is_isbn_10 else {}),
            **({"better_world_books": [isbn]} if not is_isbn_13(isbn) else {}),
        },
        **({"isbn_13": [isbn]} if is_isbn_13(isbn) else {}),
        **({"isbn_10": [asin]} if asin_is_isbn_10 else {}),
        **({"title": title} if title else {}),
        "authors": ([{"name": clean_null(product_json.get("Author"))}] if clean_null(product_json.get("Author")) else []),
        "publishers": [clean_null(product_json.get("Publisher")) or "????"],
        "source_records": [f"promise:{promise_id}:{sku}"],
        # format_date adds hyphens between YYYY-MM-DD, or use only YYYY if date is suspect.
        "publish_date": (format_date(date=publish_date, only_year=publish_date[-4:] in ("0000", "0101")) if publish_date else ""),
    }
    if not olbook["identifiers"]:
        del olbook["identifiers"]
    return olbook


def is_isbn_13(isbn: str):
    """
    Naive check for ISBN-13 identifiers.

    Returns true if given isbn is in ISBN-13 format.
    """
    return isbn and isbn[0].isdigit()


def stage_incomplete_records_for_import(olbooks: list[dict[str, Any]], metrics: JobMetrics) -> None:
    """
    For incomplete records, try to stage more complete records from BookWorm.

    This `staged` record is later used to supplement the lacking record once
    the incomplete record is processed via `/api/import`, where additional metadata,
    if found, is merged into the incoming import `rec` from the `staged` record this
    function aims to create.

    An incomplete record lacks one or more of: title, authors, or publish_date.
    See https://github.com/internetarchive/openlibrary/issues/9440.
    """
    total_records = len(olbooks)

    required_fields = ["title", "authors", "publish_date"]
    identifiers = []
    incomplete_records = 0
    for book in olbooks:
        # Only look to BookWorm if the current record is incomplete.
        if all(book.get(field) for field in required_fields):
            continue

        incomplete_records += 1
        metrics.inc("incomplete")

        # Prefer ISBN 13 as an identifier.
        isbn_10 = safeget(lambda: book.get("isbn_10", [])[0])
        isbn_13 = safeget(lambda: book.get("isbn_13", [])[0])
        identifier = to_isbn_13(isbn_13 or isbn_10 or "")

        # Fall back to B* ASIN as a last resort.
        if not identifier:
            if not (amazon := book.get("identifiers", {}).get("amazon", [])):
                continue

            identifier = amazon[0]

        identifiers.append(identifier)

    give_up = False
    checked = total_records - len(identifiers)
    consecutive_errors = 0
    metrics.progress(checked, total_records)

    async def look_up(identifier: str, slots: asyncio.Semaphore) -> None:
        nonlocal checked, consecutive_errors, give_up
        async with slots:
            if give_up:
                return
            try:
                data = await stage_bookworm_metadata_async(identifier=identifier, raise_on_error=True)
            except httpx2.HTTPError:
                result = "error"
            else:
                result = "miss" if data is None else "hit"
        metrics.inc("lookups", result=result)
        consecutive_errors = consecutive_errors + 1 if result == "error" else 0
        give_up = give_up or consecutive_errors >= MAX_CONSECUTIVE_LOOKUP_ERRORS
        checked += 1
        metrics.progress(checked, total_records)
        if checked % PROGRESS_LOG_EVERY == 0:
            logger.info("%d of %d records checked, %d incomplete", checked, total_records, incomplete_records)

    async def look_up_all() -> None:
        slots = asyncio.Semaphore(MAX_CONCURRENT_LOOKUPS)
        await asyncio.gather(*(look_up(identifier, slots) for identifier in identifiers))

    asyncio.run(look_up_all())
    if give_up:
        raise RuntimeError(f"{MAX_CONSECUTIVE_LOOKUP_ERRORS} Affiliate Server lookups in a row failed")


def batch_import(promise_id, metrics: JobMetrics, batch_size=1000, dry_run=False):
    url = "https://archive.org/download/"
    date = promise_id.split("_")[-1]
    with (
        httpx2.Client(follow_redirects=True, max_redirects=30) as client,
        client.stream("GET", f"{url}{promise_id}/DailyPallets__{date}.json", timeout=HTTP_TIMEOUT) as resp,
    ):
        resp.raise_for_status()
        olbooks_gen = (olbook for book in ijson.items(_ResponseStream(resp), "item") if (olbook := map_book_to_olbook(book, promise_id)) is not None)

        # Note: dry_run won't include BookWorm data.
        if dry_run:
            for book in olbooks_gen:
                print(json.dumps(book), flush=True)
            return None

        batch = Batch.find(promise_id) or Batch.new(promise_id)
        batch_items = [{"ia_id": b["local_id"][0], "data": b} for b in olbooks_gen]

        # Records already in import_item (from an earlier run over the same pallet) are skipped by add_items, so
        # looking them up again would only repeat work.
        new_items = [item for i in range(0, len(batch_items), batch_size) for item in batch.dedupe_items(batch_items[i : i + batch_size])]

        # Stage incomplete records for import so as to supplement their metadata via
        # `load()`. See https://github.com/internetarchive/openlibrary/issues/9440.
        stage_incomplete_records_for_import([item["data"] for item in new_items], metrics)

        added = 0
        for i in range(0, len(new_items), batch_size):
            added += batch.add_items(new_items[i : i + batch_size])
        metrics.inc("added", added)
        metrics.inc("already_present", len(batch_items) - added)
        logger.info("%s: %d records, %d added, %d already present", promise_id, len(batch_items), added, len(batch_items) - added)
        return len(batch_items)


def get_promise_items_url(start_date: str, end_date: str):
    """
    >>> get_promise_items_url('2022-12-01', '2022-12-31')
    'https://archive.org/advancedsearch.php?q=collection:bookdonationsfrombetterworldbooks+identifier:bwb_daily_pallets_*+publicdate:[2022-12-01+TO+2022-12-31]&sort=addeddate+desc&fl=identifier&rows=5000&output=json'

    >>> get_promise_items_url('2022-12-01', '2022-12-01')
    'https://archive.org/advancedsearch.php?q=collection:bookdonationsfrombetterworldbooks+identifier:bwb_daily_pallets_*&sort=addeddate+desc&fl=identifier&rows=5000&output=json'

    >>> get_promise_items_url('2022-12-01', '*')
    'https://archive.org/advancedsearch.php?q=collection:bookdonationsfrombetterworldbooks+identifier:bwb_daily_pallets_*+publicdate:[2022-12-01+TO+*]&sort=addeddate+desc&fl=identifier&rows=5000&output=json'
    """
    is_exact_date = start_date == end_date
    selector = start_date if is_exact_date else "*"
    q = f"collection:bookdonationsfrombetterworldbooks identifier:bwb_daily_pallets_{selector}"
    if not is_exact_date:
        q += f" publicdate:[{start_date} TO {end_date}]"

    return "https://archive.org/advancedsearch.php?" + urlencode(
        {
            "q": q,
            "sort": "addeddate desc",
            "fl": "identifier",
            "rows": "5000",
            "output": "json",
        }
    )


def find_promise_ids(dates: str | None) -> list[str]:
    """
    :param dates: Date or range of the promise items, as in `main()`. Empty means the past week.
    :return: Identifiers of the matching promise items, newest first.
    """
    if not dates:
        dates = f"{dt.date.today() - dt.timedelta(weeks=1)}:*"
    start_date, _, end_date = dates.partition(":")
    with httpx2.Client(follow_redirects=True, max_redirects=30) as client:
        r = client.get(get_promise_items_url(start_date, end_date or start_date), timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return [d["identifier"] for d in r.json()["response"]["docs"]]


def write_pallet_dates(dates: str | None, list_file: str) -> None:
    """Write the dates of the matching promise items to `list_file` as a JSON list, for a Workflow to run one step per date."""
    with JobMetrics("import-promise-items") as metrics:
        pallet_dates = [promise_id.rsplit("_", 1)[-1] for promise_id in find_promise_ids(dates)]
        metrics.set("pallets_listed", len(pallet_dates))
        os.makedirs(os.path.dirname(list_file) or ".", exist_ok=True)
        with open(list_file, "w") as f:
            json.dump(pallet_dates, f)


def main(ol_config: str | None = None, dates: str | None = None, dry_run: bool = False, list_file: str | None = None):
    """
    :param ol_config: Path to openlibrary.yml; without it, settings come from OL_* env vars
    :param dates: Get all promise items for this date or date range.
        E.g. "yyyy-mm-dd:yyyy-mm-dd" or just "yyyy-mm-dd" for a single date.
        "yyyy-mm-dd:*" for all dates after a certain date. Defaults to the past week.
    :param list_file: Instead of importing, write the dates of the matching promise items here as a JSON list.
    """
    if list_file:
        write_pallet_dates(dates, list_file)
        return

    with JobMetrics("import-promise-items") as metrics:
        for name in PALLET_COUNTERS:
            metrics.inc(name, 0)
        identifiers = find_promise_ids(dates)
        metrics.set("promise_items", len(identifiers))

        if not identifiers:
            logger.info("No promise items found for date(s) %s", dates)

        if not dry_run:
            load_config(ol_config)

        for promise_id in identifiers:
            if dry_run:
                print([promise_id, dry_run], flush=True)
            metrics.inc("records", batch_import(promise_id, metrics, dry_run=dry_run) or 0)
            metrics.inc("pallets_done")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    logger.setLevel(logging.INFO)

    parser = argparse.ArgumentParser(description="Adds BWB promise items (bwb_daily_pallets_* items on archive.org) to import batches.")
    parser.add_argument("ol_config", nargs="?", help="Path to openlibrary.yml; without it, settings come from OL_* env vars")
    parser.add_argument(
        "dates",
        nargs="?",
        help='Date or range of the items: "yyyy-mm-dd", "yyyy-mm-dd:yyyy-mm-dd" or "yyyy-mm-dd:*". Defaults to the past week',
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the records instead of importing them")
    parser.add_argument("--list-file", help="Write the matching items' dates to this file as a JSON list, and import nothing")
    args = parser.parse_args()
    main(args.ol_config, args.dates, args.dry_run, args.list_file)
