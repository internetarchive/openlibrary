"""Tests for the trending-now cache in openlibrary.views.loanstats."""

import datetime as dt
from unittest.mock import AsyncMock

import pytest
import web

from openlibrary.core import async_cache
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.views import loanstats


class TestTrendingNowCaching:
    def test_cached_get_trending_now_hits_cache(self, monkeypatch):
        now = dt.datetime.now()
        fake_books = [
            web.storage(work_id=101, bookshelf_id=1, created=now, updated=now),
            web.storage(work_id=102, bookshelf_id=2, created=now, updated=now),
        ]
        mock_get_recent = AsyncMock(return_value=fake_books)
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
        mock_cached = AsyncMock(return_value=fake_result)
        monkeypatch.setattr(loanstats, "get_trending_now", mock_cached)
        monkeypatch.setattr(Bookshelves, "add_solr_works_async", AsyncMock())
        monkeypatch.setattr(loanstats, "add_availability_async", AsyncMock())

        res = await loanstats.get_trending_books(since_days=0, since_hours=0, limit=20, page=1)
        mock_cached.assert_awaited_once_with(limit=20, page=1)
        assert res == [{"key": "/works/OL201W"}]

    @pytest.mark.asyncio
    async def test_get_trending_books_reads_live_availability_for_its_first_edition(self, monkeypatch):
        """The trending API and the carousels built after the page loads answer with archive.org's live state."""
        edition = {"key": "/books/OL1M", "ia": ["borrowme"]}
        work = {"key": "/works/OL201W", "editions": {"docs": [edition]}}
        monkeypatch.setattr(loanstats, "get_trending_now", AsyncMock(return_value=[web.storage(work_id=201, work=work)]))
        monkeypatch.setattr(Bookshelves, "add_solr_works_async", AsyncMock())
        add_availability = AsyncMock()
        monkeypatch.setattr(loanstats, "add_availability_async", add_availability)

        assert await loanstats.get_trending_books(since_days=0, since_hours=0) == [work]
        add_availability.assert_awaited_once_with([edition])

    @pytest.mark.asyncio
    async def test_get_trending_books_forever_counts_all_logs_once(self, monkeypatch):
        async def add_works(books, fields=None):
            for book in books:
                assert "work" not in book
                book["work"] = {"key": f"/works/OL{book['work_id']}W"}

        mock_most_logged = AsyncMock(return_value=[{"work_id": 201, "cnt": 5}])
        monkeypatch.setattr(Bookshelves, "most_logged_books", mock_most_logged)
        monkeypatch.setattr(Bookshelves, "add_solr_works_async", add_works)
        monkeypatch.setattr(loanstats, "add_availability_async", AsyncMock())
        await async_cache.cache.clear()

        for _ in range(2):
            works = await loanstats.get_trending_books(since_days=loanstats.SINCE_DAYS["forever"])
            assert works == [{"key": "/works/OL201W"}]
        mock_most_logged.assert_awaited_once()
        assert mock_most_logged.await_args.kwargs.get("since") is None

        await loanstats.get_trending_books(since_days=None, page=2)
        assert mock_most_logged.await_count == 2
        await async_cache.cache.clear()
