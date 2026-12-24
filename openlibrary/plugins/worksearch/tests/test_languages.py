"""Tests for locale-aware sorting of language names (#11962)."""

import asyncio
import datetime as dt
from typing import Literal
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from openlibrary.core import async_cache
from openlibrary.plugins.worksearch import languages
from openlibrary.utils.solr import SolrUnavailableError


async def _get_sorted(
    user_lang: str,
    sort: Literal["count", "name", "ebook_edition_count"],
    names: dict[str, str],
    counts: list[tuple[str, int]],
):
    summary = {"work": counts, "ebook": [], "names": {key: (name, {}) for key, name in names.items()}}
    with patch.object(languages, "get_language_summary", AsyncMock(return_value=summary)):
        return await languages.get_top_languages(500, user_lang=user_lang, sort=sort)


class TestGetTopLanguagesNameSort:
    @pytest.mark.asyncio
    async def test_croatian_diacritics_sort_with_base_letter(self):
        # In hr, č is a letter of its own that follows all plain "c" words,
        # instead of being dumped at the end of the list (#11962).
        names = {
            "/languages/dan": "Dansk",
            "/languages/ces": "Čeština",
            "/languages/cat": "Català",
            "/languages/cym": "Cymraeg",
        }
        counts = [("/languages/dan", 10), ("/languages/ces", 9), ("/languages/cat", 8), ("/languages/cym", 7)]

        results = await _get_sorted("hr", "name", names, counts)

        assert [r.name for r in results] == ["Català", "Cymraeg", "Čeština", "Dansk"]

    @pytest.mark.asyncio
    async def test_sort_order_depends_on_user_locale(self):
        # ö is a separate letter that follows z in Swedish, but is treated
        # as "o" in English — each user gets their own locale's order.
        names = {"/languages/zul": "Zulu", "/languages/ola": "Öland"}
        counts = [("/languages/zul", 10), ("/languages/ola", 9)]

        swedish = await _get_sorted("sv", "name", names, counts)
        english = await _get_sorted("en", "name", names, counts)

        assert [r.name for r in swedish] == ["Zulu", "Öland"]
        assert [r.name for r in english] == ["Öland", "Zulu"]

    @pytest.mark.asyncio
    async def test_case_does_not_affect_order(self):
        names = {"/languages/eng": "english", "/languages/epo": "ESPERANTO"}
        counts = [("/languages/eng", 10), ("/languages/epo", 9)]

        results = await _get_sorted("en", "name", names, counts)

        assert [r.name for r in results] == ["english", "ESPERANTO"]

    @pytest.mark.asyncio
    async def test_count_sort_still_works(self):
        names = {"/languages/eng": "English", "/languages/epo": "Esperanto"}
        counts = [("/languages/eng", 5), ("/languages/epo", 100)]

        results = await _get_sorted("en", "count", names, counts)

        assert [r.key for r in results] == ["/languages/epo", "/languages/eng"]


class TestGetCollator:
    def test_collator_is_cached_per_locale(self):
        assert languages._get_collator("hr") is languages._get_collator("hr")
        assert languages._get_collator("hr") is not languages._get_collator("sv")

    def test_primary_strength_ignores_case_and_diacritics(self):
        collator = languages._get_collator("en")

        assert collator.getSortKey("Čeština") == collator.getSortKey("cestina")
        assert collator.getSortKey("Français") == collator.getSortKey("FRANCAIS")

    def test_unknown_locale_does_not_crash(self):
        collator = languages._get_collator("zz_QQ")

        assert collator.getSortKey("abc")


LANGUAGE_DATA = [
    {"key": "/languages/eng", "name": "English", "name_translated": {"fr": ["anglais"], "de": []}},
    {"key": "/languages/fre", "name": "French", "name_translated": {"fr": ["français"]}},
    {"key": "/languages/old", "name": "Old", "deprecated": True},
]


@pytest_asyncio.fixture
async def summary_sources():
    """The Solr counts and infobase data behind get_language_summary, and an empty cache around each test."""

    async def counts(solr_type, ebook_access=None):
        return [("/languages/fre", 2)] if ebook_access else [("/languages/eng", 10), ("/languages/fre", 5), ("/languages/xyz", 1)]

    await async_cache.cache.clear()
    with (
        patch.object(languages, "get_all_language_counts", AsyncMock(side_effect=counts)) as fetch_counts,
        patch.object(languages, "latest_data_of_type", AsyncMock(return_value=LANGUAGE_DATA)) as fetch_data,
    ):
        yield fetch_counts, fetch_data
    await async_cache.cache.clear()


class TestLanguageSummaryCache:
    @pytest.mark.asyncio
    async def test_names_follow_the_user_language(self, summary_sources):
        french = await languages.get_top_languages(10, user_lang="fr")
        german = await languages.get_top_languages(10, user_lang="de")

        assert [(r.key, r.name, r.count, r.ebook_edition_count) for r in french] == [
            ("/languages/eng", "anglais", 10, 0),
            ("/languages/fre", "français", 5, 2),
            # Like get_language_name, a language infobase doesn't know keeps its key as its name
            ("/languages/xyz", "/languages/xyz", 1, 0),
        ]
        assert [r.name for r in german] == ["English", "French", "/languages/xyz"]

    @pytest.mark.asyncio
    async def test_deprecated_languages_have_no_name(self, summary_sources):
        summary = await languages.get_language_summary()

        assert "/languages/old" not in summary["names"]

    @pytest.mark.asyncio
    async def test_summary_is_computed_once_for_every_ui_language(self, summary_sources):
        fetch_counts, fetch_data = summary_sources

        for user_lang in ("en", "fr", "de", "en"):
            await languages.get_top_languages(10, user_lang=user_lang, sort="name")

        assert fetch_counts.await_count == 2  # works and borrowable editions, once each
        assert fetch_data.await_count == 1

    @pytest.mark.asyncio
    async def test_concurrent_cold_misses_share_one_computation(self, summary_sources):
        fetch_counts, fetch_data = summary_sources

        await asyncio.gather(*(languages.get_top_languages(10, user_lang="en") for _ in range(20)))

        assert fetch_counts.await_count == 2
        assert fetch_data.await_count == 1


async def _finish_refreshes():
    for _ in range(20):
        await asyncio.sleep(0)


class TestSolrTrouble:
    @pytest.mark.asyncio
    async def test_a_failed_refresh_keeps_the_old_counts_and_is_not_repeated(self, summary_sources):
        fetch_counts, _ = summary_sources
        summary = await languages.get_language_summary()
        # Make a refresh due, and forget the latest attempt
        await async_cache.cache.delete_match("rate_limit:*get_language_summary*")
        async for key in async_cache.cache.scan("early:*get_language_summary*"):
            refresh_at, value = await async_cache.cache.get(key)
            await async_cache.cache.set(key, [refresh_at - dt.timedelta(days=2), value], expire=60)
        fetch_counts.reset_mock()
        # The work counts succeed and the ebook counts fail
        fetch_counts.side_effect = [[], RuntimeError("solr down")]

        for _ in range(10):
            assert await languages.get_language_summary() == summary
            await _finish_refreshes()

        assert fetch_counts.await_count == 2

    @pytest.mark.asyncio
    async def test_a_failure_with_nothing_cached_is_not_repeated(self, summary_sources):
        fetch_counts, _ = summary_sources
        fetch_counts.side_effect = RuntimeError("solr down")

        for _ in range(3):
            with pytest.raises(SolrUnavailableError):
                await languages.get_top_languages(10, user_lang="en")

        assert fetch_counts.await_count == 1

    @pytest.mark.asyncio
    async def test_nobody_waits_or_asks_solr_while_another_process_does(self, summary_sources):
        fetch_counts, _ = summary_sources
        await languages.get_language_summary()
        # As another process sees it before the answer is saved: only the attempt is in the cache
        await async_cache.cache.delete_match("early:*get_language_summary*")
        fetch_counts.reset_mock()

        with pytest.raises(SolrUnavailableError):
            await languages.get_top_languages(10, user_lang="en")

        assert fetch_counts.await_count == 0
