#!/usr/bin/env python3
"""
PYTHONPATH=. python ./scripts/update_stale_ocaid_references.py /olsystem/etc/openlibrary.yml --since "2025-03" --statefile "statefile.json"

# e.g. https://openlibrary.org/recentchanges/2025/03/16/bulk_update/146351306
"""

import datetime as dt
import json
import logging
import os
import time
from email.utils import parsedate_to_datetime
from itertools import batched

import _init_path  # noqa: F401  Imported for its side effect of setting PYTHONPATH
import httpx2
import web

from infogami import config
from openlibrary.accounts import RunAs
from openlibrary.setup import setup_for_script
from openlibrary.utils.request_context import site
from scripts.solr_builder.solr_builder.fn_to_cli import FnToCLI

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")


_RETRYABLE_ERRORS = (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.ReadError, httpx2.ReadTimeout, httpx2.ProtocolError)
_RETRY_METHODS = ("HEAD", "GET", "OPTIONS")


def _retry_delay(response: httpx2.Response | None, attempt: int, backoff_factor: float) -> float:
    """urllib3's backoff schedule: 0 before the first retry, then backoff_factor * 2**attempt."""
    if response is not None and (retry_after := response.headers.get("Retry-After")):
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            try:
                return max(0.0, (parsedate_to_datetime(retry_after) - dt.datetime.now(dt.UTC)).total_seconds())
            except TypeError, ValueError:
                return 0.0
    return 0.0 if attempt == 0 else min(120.0, backoff_factor * (2**attempt))


class _RetryTransport(httpx2.BaseTransport):
    """Status and connection/read error retries, matching the old urllib3 Retry."""

    def __init__(self, transport: httpx2.BaseTransport, total_retries: int, backoff_factor: float, status_forcelist: tuple[int, ...]):
        self.transport = transport
        self.total_retries = total_retries
        self.backoff_factor = backoff_factor
        self.status_forcelist = status_forcelist

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        for attempt in range(self.total_retries + 1):
            try:
                response = self.transport.handle_request(request)
                response.read()
            except _RETRYABLE_ERRORS:
                if request.method not in _RETRY_METHODS or attempt == self.total_retries:
                    raise
                if delay := _retry_delay(None, attempt, self.backoff_factor):
                    time.sleep(delay)
                continue
            if request.method not in _RETRY_METHODS or attempt == self.total_retries or response.status_code not in self.status_forcelist:
                return response
            delay = _retry_delay(response, attempt, self.backoff_factor)
            response.close()
            if delay:
                time.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover


def create_session_with_retries(
    total_retries=5,
    backoff_factor=1,
    status_forcelist=(500, 502, 503, 504),  # Common server errors
) -> httpx2.Client:
    """Creates an httpx2 Client configured with automatic retries."""
    return httpx2.Client(
        transport=_RetryTransport(httpx2.HTTPTransport(), total_retries, backoff_factor, status_forcelist),
        follow_redirects=True,
        max_redirects=5,
    )


def get_dark_ol_editions(s3_keys, rows=10_000, since=None, until=None, statefile=None):
    if not s3_keys or not all(k in s3_keys for k in ("s3_key", "s3_secret")):
        raise ValueError("Invalid S3 keys provided")
    scrape_api_url = "https://archive.org/services/search/v1/scrape"
    headers = {"authorization": "LOW {s3_key}:{s3_secret}".format(**s3_keys)}
    fields = ["identifier", "curatenote", "curatedate", "openlibrary_edition"]
    q = "openlibrary_edition:*"
    if since or until:
        q = " AND ".join((q, f"curatedate:[{since or '*'} TO {until or '*'}]"))

    query_params = {
        "q": q,
        "count": rows,
        "scope": "dark",
        "service": "metadata__dark",
        "fields": ",".join(fields),
    }

    # Create a session with configured retries
    session = create_session_with_retries(total_retries=5, backoff_factor=1)

    batch = 1
    cursor = ""
    editions = {}
    while cursor is not None:
        if cursor:
            query_params["cursor"] = cursor

        response = session.get(scrape_api_url, headers=headers, params=query_params, timeout=60)
        response.raise_for_status()
        data = response.json()
        cursor = data.get("cursor")
        editions.update(
            {
                # Edition key `/books/OL123M` mapped to its ES dark item metadata
                f"/books/{doc['openlibrary_edition']}": doc
                for doc in data.get("items", [])
            }
        )
        print(f"Fetching batch {batch}; adding {len(data.get('items', []))} items -> {len(editions)}")
        batch += 1
    if statefile:
        with open(statefile, "w") as fout:
            json.dump(editions, fout)
    return editions


def disassociate_dark_ocaids(s3_keys, es_editions, test=True):
    counts = {
        "processed": 0,
        "dirty": 0,
        "updated": 0,
        "batches": 0,
        "total": len(es_editions),
    }

    edition_keys = list(es_editions.keys())

    # Process ocaids in batches of 1000
    BATCH_SIZE = 1_000
    for batch_keys in batched(edition_keys, BATCH_SIZE, strict=False):
        ol_editions = site.get().get_many(list(batch_keys))

        updated_eds = []
        for ed in ol_editions:
            counts["processed"] += 1
            es_id = es_editions[ed.key]["identifier"]
            ed_dict = ed.dict()
            if ed_dict.get("ocaid") == es_id:
                counts["dirty"] += 1
                del ed_dict["ocaid"]
                updated_eds.append(ed_dict)

        if updated_eds and not test:
            counts["updated"] += len(updated_eds)
            with RunAs("ImportBot"):
                web.ctx.ip = web.ctx.ip or "127.0.0.1"
                site.get().save_many(
                    updated_eds,
                    comment="Redacting ocaids",
                    action="bulk-update-edition-ocaid",
                )
        print(counts)
        counts["batches"] += 1
    return counts


def main(
    ol_config: str,
    since: str | None = None,
    until: str | None = None,
    statefile: str | None = None,
    test: bool = True,
):
    setup_for_script(ol_config)
    s3_keys = config.get("ia_ol_metadata_write_s3")  # XXX needs dark scope
    if statefile and os.path.exists(statefile):
        with open(statefile) as fin:
            es_editions = json.load(fin)
    else:
        es_editions = get_dark_ol_editions(s3_keys, since=since, until=until, statefile=statefile)
    counts = disassociate_dark_ocaids(s3_keys, es_editions, test=test)
    print(counts)


if __name__ == "__main__":
    FnToCLI(main).run()
