"""Tests for the trending-now cache in openlibrary.views.loanstats."""

import datetime as dt
from unittest.mock import AsyncMock, MagicMock

import pytest
import web

from openlibrary.core.bookshelves import Bookshelves
from openlibrary.views import loanstats


class TestTrendingNowCaching:
    def test_cached_get_trending_now_hits_cache(self, monkeypatch):
        now = dt.datetime.now()
        fake_books = [
            web.storage(work_id=101, bookshelf_id=1, created=now, updated=now),
            web.storage(work_id=102, bookshelf_id=2, created=now, updated=now),
        ]
        mock_get_recent = MagicMock(return_value=fake_books)
        monkeypatch.setattr(Bookshelves, "get_recently_logged_books", mock_get_recent)

        # First call hits the mock DB
        res1 = loanstats.cached_get_trending_now(limit=99, page=99)
        assert len(res1) == 2
        assert res1[0]["work_id"] == 101
        assert isinstance(res1[0]["created"], dt.datetime)
        assert mock_get_recent.call_count == 1

        # Second call with the same parameters must be served from cache
        res2 = loanstats.cached_get_trending_now(limit=99, page=99)
        assert len(res2) == 2
        assert res2[0]["work_id"] == 101
        assert isinstance(res2[0]["created"], dt.datetime)
        assert mock_get_recent.call_count == 1

        # In-place mutations on returned items must not poison the cache
        res1[0]["work"] = {"title": "Mutated Work"}
        res3 = loanstats.cached_get_trending_now(limit=99, page=99)
        assert "work" not in res3[0]

    @pytest.mark.asyncio
    async def test_get_trending_books_now_calls_cached_helper(self, monkeypatch):
        fake_result = [web.storage(work_id=201, work={"key": "/works/OL201W"})]
        mock_cached = MagicMock(return_value=fake_result)
        monkeypatch.setattr(loanstats, "cached_get_trending_now", mock_cached)
        monkeypatch.setattr(Bookshelves, "add_solr_works_async", AsyncMock())

        res = await loanstats.get_trending_books(since_days=0, since_hours=0, limit=20, page=1)
        mock_cached.assert_called_once_with(limit=20, page=1)
        assert res == [{"key": "/works/OL201W"}]


def chart_rows(blocks: dict[int, list[int]]) -> list[dict]:
    """``period_rankings`` rows from ``{block: [work_id, ...]}`` listed in rank order; counts fall with rank."""
    return [{"work_id": work_id, "block": block, "cnt": 100 - rank, "rank": rank} for block, ids in blocks.items() for rank, work_id in enumerate(ids, 1)]


class TestBuildChart:
    def test_ranks_the_current_block_with_moves_and_streaks(self):
        rows = chart_rows({0: [1, 2, 3, 4], 1: [2, 1, 3], 2: [1, 3], 3: [3]})
        chart = loanstats.build_chart(rows)
        assert [e["work_id"] for e in chart] == [1, 2, 3, 4]
        by_id = {e["work_id"]: e for e in chart}
        assert by_id[1] == {"work_id": 1, "rank": 1, "cnt": 99, "delta": 1, "streak": 3}  # 2nd → 1st, on the list 3 periods
        assert by_id[2]["delta"] == -1  # 1st → 2nd
        assert by_id[2]["streak"] == 2  # missing from block 2 ends the streak
        assert by_id[3] == {"work_id": 3, "rank": 3, "cnt": 97, "delta": 0, "streak": 4}
        assert by_id[4]["delta"] is None  # new to the list
        assert by_id[4]["streak"] == 1

    def test_empty(self):
        assert loanstats.build_chart([]) == []


class TestChartViews:
    @pytest.fixture
    def charts(self, monkeypatch):
        weekly = loanstats.build_chart(chart_rows({0: [1, 2, 3, 4, 5], 1: [5, 4, 1, 2]}))
        forever = loanstats.build_chart(chart_rows({0: [1, 2]}))
        monkeypatch.setattr(loanstats, "cached_chart", lambda period: {"weekly": weekly, "forever": forever}[period])
        return weekly

    def test_breakouts_drop_the_all_time_favourites(self, charts):
        assert [e["work_id"] for e in loanstats.chart_for("breakouts")] == [3, 4, 5]

    def test_a_period_is_its_own_chart(self, charts):
        assert loanstats.chart_for("weekly") is charts


@pytest.mark.asyncio
async def test_rising_work_ids_keeps_only_works(monkeypatch):
    search = AsyncMock(return_value={"docs": [{"key": "/works/OL12W"}, {"key": "/books/OL3M"}, {"key": "/works/OL7W"}]})
    monkeypatch.setattr(loanstats, "work_search_async", search)
    assert await loanstats.rising_work_ids(20, 3) == [{"work_id": 12}, {"work_id": 7}]
    assert search.await_args.kwargs["sort"] == "trending"
    assert search.await_args.kwargs["page"] == 3
