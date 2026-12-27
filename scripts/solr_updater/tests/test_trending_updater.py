import asyncio
from datetime import UTC, datetime
from unittest.mock import MagicMock
from urllib.parse import parse_qs

import duckdb

from openlibrary.utils.job_metrics import JobMetrics
from scripts.solr_updater.trending_updater import update, z_score

COLUMNS = "page_type, work_key, edition_key, agent_type, views"


def write(path, select, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    duckdb.sql(f"SELECT {select} FROM (VALUES {', '.join(map(str, rows))}) t({COLUMNS})").write_parquet(str(path))


def Response(data):
    return MagicMock(json=lambda: data)


class FakeSolr:
    """Knows two works, the first with two editions, and holds a score for a third work that's no longer viewed."""

    def __init__(self, merged=()):
        self.docs = {
            "/works/OL1W": {},
            "/books/OL1M": {"work_key": ["OL1W"]},
            "/books/OL5M": {"work_key": ["OL1W"]},
            "/books/OL8M": {},
            "/works/OL2W": {},
            "/works/OL3W": {},
        }
        self.updates: list[dict] = []
        # Works merged away while the update runs: Solr deletes them once it's asked to change one
        self.merged = set(merged)

    async def raw_request(self, path, payload, _timeout=None):
        params = {k: v[0] for k, v in parse_qs(payload).items()}
        if "fq" in params:
            keys = params["fq"].removeprefix("{!terms f=key}").split(",")
            return Response({"response": {"docs": [{"key": k} | self.docs[k] for k in keys if k in self.docs]}})
        if params["cursorMark"] == "*":
            return Response({"response": {"docs": [{"key": "/works/OL3W", "trending_score_hourly_sum": 5, "trending_z_score": 1.5}]}, "nextCursorMark": "a"})
        return Response({"response": {"docs": []}, "nextCursorMark": "a"})

    async def update_in_place_async(self, request, commit=False, _timeout=None):
        if any(update["key"] in self.merged for update in request):
            self.docs = {key: doc for key, doc in self.docs.items() if key not in self.merged}
            return {"error": {"msg": "Can't find document"}}
        self.updates.extend(request)
        return {"responseHeader": {"status": 0}}


def test_z_score():
    assert z_score(500, [0, 0, 0, 3, 0, 0, 0]) == 0.0
    assert z_score(40, [2, 2, 2, 2, 2, 2, 2]) == 38.0


def test_update(tmp_path):
    keys = "page_type, nullif(work_key, '') AS work_key, nullif(edition_key, '') AS edition_key, agent_type, views::BIGINT AS views"
    write(
        tmp_path / "hourly/2026-12-16/22.parquet",
        "'2026-12-16 22:00'::TIMESTAMP AS window_start, " + keys,
        [
            ("work", "OL1W", "", "user", 30),
            ("edition", "", "OL1M", "user", 10),
            ("work", "OL2W", "", "automated", 50),
            ("work", "OL9W", "", "user", 4),
            ("edition", "", "OL8M", "user", 6),
        ],
    )

    def run(merged=()):
        solr = FakeSolr(merged)
        with JobMetrics("trending-update") as metrics:
            asyncio.run(update(str(tmp_path), solr, datetime(2026, 12, 16, 23, 15, tzinfo=UTC), metrics))
        return sorted(solr.updates, key=lambda u: u["key"])

    # OL1W's work and edition views add up; bots' views and works Solr doesn't have are left out
    ol3w = {"key": "/works/OL3W", "trending_score_hourly_sum": {"set": 0}, "trending_z_score": {"set": 0.0}}
    assert run() == [{"key": "/works/OL1W", "trending_score_hourly_sum": {"set": 40}, "trending_z_score": {"set": 0.0}}, ol3w]

    write(tmp_path / "daily/2026-12-15.parquet", "'2026-12-15'::DATE AS date, " + keys, [("edition", "", "OL1M", "user", 14), ("edition", "", "OL5M", "user", 6)])
    # OL5M has no views in the last 24 hours, but its views still count in OL1W's past days
    z = z_score(40, [20, 0, 0, 0, 0, 0, 0])
    assert run() == [{"key": "/works/OL1W", "trending_score_hourly_sum": {"set": 40}, "trending_z_score": {"set": z}}, ol3w]

    # OL1W is merged away while the update runs, so it's left out and the rest is still written
    assert run(merged={"/works/OL1W"}) == [ol3w]
