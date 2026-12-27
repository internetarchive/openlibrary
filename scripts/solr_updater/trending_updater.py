#!/usr/bin/env python3
"""Write trending scores to Solr from the page views in the page view store (scripts/drain_pageviews.py).

Run hourly, after the drain. Each run recomputes, from user views of each work's work and edition pages:

* ``trending_score_hourly_sum``: the work's views in the last 24 hours.
* ``trending_z_score``: how far that is above the work's usual day, ``(sum - mean) / (standard deviation + 1)`` over the
  last 7 days, or 0 when there are too few views to tell.

Only works whose scores changed are written; works with no views in the last 24 hours go back to 0.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
from datetime import UTC, datetime, timedelta
from statistics import fmean, pstdev
from urllib.parse import urlencode

from openlibrary.settings import load_settings
from openlibrary.utils.job_metrics import JobMetrics
from openlibrary.utils.solr import Solr
from scripts.drain_pageviews import connect

DAYS = 7
BATCH = 10_000
SOLR_TIMEOUT = 300

# Edition pages record only the edition, so both are mapped to their work through Solr
_KEY = "if(page_type = 'work', '/works/' || work_key, '/books/' || edition_key)"
_USER_VIEWS = "agent_type = 'user' AND page_type IN ('work', 'edition')"
# For each work with views in the hourly files: their total, and its views in each daily file (one day each)
_SCORES = f"""
    WITH days AS (
        SELECT works.work, filename LIKE '%/hourly/%' AS recent, filename, sum(views) AS n
        FROM read_parquet(?, union_by_name = true, filename = true) JOIN works ON works.key = {_KEY}
        WHERE {_USER_VIEWS} GROUP BY ALL
    )
    SELECT work, sum(n) FILTER (recent)::BIGINT AS n, coalesce(list(n::BIGINT) FILTER (NOT recent), []) FROM days GROUP BY work HAVING n > 0
"""
# Works that have scores now, so the ones that lost their views can be set back to 0
_SCORED = "trending_score_hourly_sum:[1 TO *] OR trending_z_score:{0 TO *] OR trending_z_score:[* TO 0}"


def z_score(value: int, past: list[int]) -> float:
    # A page that goes from nothing to a burst of views, as bots' pages do, isn't trending
    if sum(past) + value < 30 or sum(past) < 8:
        return 0.0
    return round((value - fmean(past)) / (pstdev(past) + 1), 2)


async def select(solr: Solr, params: dict) -> dict:
    response = await solr.raw_request("/select", urlencode(params), _timeout=SOLR_TIMEOUT)
    response.raise_for_status()
    return response.json()


async def works_of(solr: Solr, keys: list[str]) -> dict[str, str]:
    """The work of each work or edition key Solr has."""
    works: dict[str, str] = {}
    for batch in itertools.batched(keys, BATCH, strict=False):
        data = await select(solr, {"q": "*:*", "fq": "{!terms f=key}" + ",".join(batch), "fl": "key,work_key", "rows": len(batch)})
        for doc in data["response"]["docs"]:
            if doc["key"].startswith("/works/"):
                works[doc["key"]] = doc["key"]
            elif doc.get("work_key"):
                works[doc["key"]] = f"/works/{doc['work_key'][0]}"
    return works


async def scored_works(solr: Solr) -> dict[str, tuple[int, float]]:
    params = {"q": _SCORED, "fl": "key,trending_score_hourly_sum,trending_z_score", "sort": "key asc", "rows": BATCH, "cursorMark": "*"}
    scores: dict[str, tuple[int, float]] = {}
    while True:
        data = await select(solr, params)
        scores |= {doc["key"]: (doc.get("trending_score_hourly_sum", 0), doc.get("trending_z_score", 0.0)) for doc in data["response"]["docs"]}
        if data["nextCursorMark"] == params["cursorMark"]:
            return scores
        params["cursorMark"] = data["nextCursorMark"]


async def update(store: str, solr: Solr, now: datetime, metrics: JobMetrics, dry_run: bool = False) -> None:
    con = connect(store)
    files = {file for (file,) in con.execute("SELECT file FROM glob(?)", [store + "/**/*.parquet"]).fetchall()}
    hour = now.replace(minute=0, second=0, microsecond=0)
    hourly = [path for i in range(1, 25) if (path := f"{store}/hourly/{hour - timedelta(hours=i):%Y-%m-%d/%H}.parquet") in files]
    daily = [path for i in range(1, DAYS + 1) if (path := f"{store}/daily/{now.date() - timedelta(days=i):%Y-%m-%d}.parquet") in files]
    metrics.set("hourly_files", len(hourly))
    metrics.set("daily_files", len(daily))
    if not hourly:
        # Not "nothing is trending": the store is unreachable or the drain has stopped
        raise SystemExit(f"No hourly files in the last 24 hours in {store}")

    with metrics.timed("seconds", step="read_pages"):
        pages = [
            key for (key,) in con.execute(f"SELECT DISTINCT {_KEY} FROM read_parquet(?, union_by_name = true) WHERE {_USER_VIEWS}", [hourly + daily]).fetchall()
        ]
    with metrics.timed("seconds", step="look_up_works"):
        works = await works_of(solr, pages)
    metrics.inc("pages", len(pages))
    metrics.inc("pages_without_work", len(pages) - len(works))

    with metrics.timed("seconds", step="score"):
        con.execute("CREATE TABLE works AS SELECT unnest(?::VARCHAR[]) AS key, unnest(?::VARCHAR[]) AS work", [list(works), list(works.values())])
        # A day with no views isn't in the list, so the days are padded with 0s
        scores = {work: (n, z_score(n, past + [0] * (DAYS - len(past)))) for work, n, past in con.execute(_SCORES, [hourly + daily]).fetchall()}
    metrics.inc("works", len(scores))

    if dry_run:
        for work, (n, z) in sorted(scores.items(), key=lambda item: (item[1][1], item[1][0]), reverse=True)[:25]:
            print(f"{work}\t{n}\t{z}")
        return
    with metrics.timed("seconds", step="read_old_scores"):
        old = await scored_works(solr)
    with metrics.timed("seconds", step="write"):
        changes = [
            {"key": work, "trending_score_hourly_sum": {"set": n}, "trending_z_score": {"set": z}}
            for work, (n, z) in (dict.fromkeys(old, (0, 0.0)) | scores).items()
            if old.get(work, (0, 0.0)) != (n, z)
        ]
        if changes:
            response = await solr.update_in_place_async(changes, commit=True, _timeout=SOLR_TIMEOUT)
            if "error" in response:
                # A work merged away since it was looked up is gone from Solr, and Solr rejects the whole update over it
                works = await works_of(solr, [str(change["key"]) for change in changes])
                changes = [change for change in changes if change["key"] in works]
                response = await solr.update_in_place_async(changes, commit=True, _timeout=SOLR_TIMEOUT)
            if "error" in response:
                raise RuntimeError(f"Solr rejected the update: {response['error']}")
    metrics.inc("updated", len(changes))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("store", help="the page view store: a folder, or an s3://bucket URI, as for scripts/drain_pageviews.py")
    parser.add_argument("--dry-run", action="store_true", help="print the top works instead of writing to Solr")
    args = parser.parse_args()
    solr = Solr(load_settings(None).plugin_worksearch__solr_base_url)
    with JobMetrics("trending-update") as metrics:
        asyncio.run(update(args.store, solr, datetime.now(UTC), metrics, args.dry_run))
