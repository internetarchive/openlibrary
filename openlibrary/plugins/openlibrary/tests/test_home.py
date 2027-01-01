import asyncio
import datetime as dt
import json
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
import pytest_asyncio

from openlibrary.core import admin, async_cache
from openlibrary.core.admin import Stats
from openlibrary.core.carousels import format_book_data
from openlibrary.plugins.openlibrary import home


def series(*values, complete=True):
    """A stat whose daily counts are `values`; `complete` is whether every doc in the window has it."""
    stat = MagicMock()
    stat.get_counts.return_value = list(enumerate(values))
    stat.has_counts.return_value = complete
    return stat


class TestLibraryStats:
    """The compact stats card: a 28-day total and a sparkline per series."""

    def test_compact_number(self):
        assert [home.compact_number(n) for n in (0, 999, 1000, 1234, 9960, 18400, 96400, 412000, 1_200_000, 12_000_000)] == [
            "0",
            "999",
            "1K",
            "1.2K",
            "10K",
            "18K",
            "96K",
            "412K",
            "1.2M",
            "12M",
        ]

    def test_compact_number_translates_abbreviations(self):
        translations = {"%(count)sK": "%(count)s tis.", "%(count)sM": "mil. %(count)s"}
        with patch("openlibrary.i18n.load_translations") as load:
            load.return_value.ugettext.side_effect = translations.get
            assert [home.compact_number(n) for n in (999, 1000, 1234, 96400, 1_200_000, 12_000_000)] == [
                "999",
                "1 tis.",
                "1.2 tis.",
                "96 tis.",
                "mil. 1.2",
                "mil. 12",
            ]

    def test_sparkline_scale_spans_at_least_12_percent_of_the_peak(self):
        # A doubling fills the box.
        assert home.sparkline_points([5, 10], width=120, height=28) == "2.0,26.0 118.0,2.0"
        # A 10% rise climbs most of a 12% span.
        assert home.sparkline_points([90, 100], width=120, height=28) == "2.0,22.0 118.0,2.0"
        assert home.sparkline_points([3, 3], width=120, height=28) == "2.0,2.0 118.0,2.0"

    def test_sparkline_skips_days_with_no_count(self):
        assert home.sparkline_points([10, 0, 10], width=120, height=28) == "2.0,2.0 118.0,2.0"
        assert home.sparkline_points([]) == ""
        assert home.sparkline_points([0, 0]) == ""

    def test_rolling_average_skips_days_with_no_count(self):
        assert home.rolling_average([2, 4, 0, 6], window=2) == [2, 3, 4, 6]
        assert home.rolling_average([0, 0, 5], window=2) == [0, 0, 5]

    def test_percent_change_runs_from_the_first_point_to_the_last(self):
        assert home.percent_change([100, 300, 150]) == 50
        assert home.percent_change([100, 50, 90]) == -10
        # Days with no count at either end don't anchor the change.
        assert home.percent_change([0, 100, 120, 0]) == 20
        assert home.percent_change([100]) is None

    def test_metrics_in_order_and_empty_series_dropped(self):
        stats = {
            "members": series(100, 200, 300),
            "catalog_edits": series(1500, 1600),
            "loans": series(None, 7),
            "list_edits": series(40, 50),
            "lists": series(0, 0, 0),
        }
        metrics = home.get_library_stats(home.read_library_counts(stats))
        assert [(m["label"], m["value"], m["href"]) for m in metrics] == [
            ("New Members", "600", "/stats"),
            ("Books Read", "7", "/subjects/in_library#ebooks=true"),
            ("Catalog Edits", "3.1K", "/recentchanges"),
            ("Lists Updated", "90", "/lists"),
        ]
        assert metrics[0]["points"] == home.sparkline_points([100, 150, 200])
        assert home.get_library_stats(None) == []

    def test_older_series_stand_in_until_the_newer_ones_cover_the_window(self):
        # The newer keys have a few days of data; summing those as a month would be wrong.
        stats = {
            "catalog_edits": series(300, complete=False),
            "human_edits": series(1500, 1600),
            "list_edits": series(40, complete=False),
            "lists": series(3, 4),
        }
        assert [(m["label"], m["value"]) for m in home.get_library_stats(home.read_library_counts(stats))] == [("Catalog Edits", "3.1K"), ("Lists Created", "7")]
        assert stats["catalog_edits"].has_counts.call_args.args == (34,)

    def test_has_counts_needs_the_key_in_every_doc_of_the_window(self):
        docs = [{"_key": f"counts-2026-10-{day:02d}", "members": 1} for day in range(1, 6)]
        docs[-1]["list_edits"] = 1
        assert Stats(docs, "members", "total_members").has_counts(5)
        assert not Stats(docs, "list_edits", "list_edits").has_counts(5)
        assert Stats(docs, "list_edits", "list_edits").has_counts(1)
        assert not Stats([], "members", "total_members").has_counts(5)

    def test_change_follows_the_line_not_the_monthly_average(self):
        # Busy early, quiet late: the 28-day total is high but the line, and so the change, falls.
        stat = MagicMock()
        stat.get_counts.return_value = list(enumerate([100] * 20 + [80] * 14))
        metric = home.get_library_stats(home.read_library_counts({"members": stat}))[0]
        assert metric["change"] == -20
        assert stat.get_counts.call_args.args == (34,)

    def test_mock_stats_cover_the_window_oldest_first(self):
        stats = admin.mock_get_stats(56)
        counts = stats["members"].get_counts(56, times=True)
        assert len(counts) == 56
        assert [day for day, _count in counts] == sorted(day for day, _count in counts)
        assert all(count > 0 for _day, count in counts)


TILE_GENRES = [
    {"name": "Horror", "slug": "horror", "query": "horror*", "kind": "genre", "subgenres": []},
    {
        "name": "History",
        "slug": "history",
        "query": "history*",
        "kind": "subject",
        "subgenres": [
            {
                "name": "World War II",
                "slug": "world-war-ii",
                "query": "world_war_1939-1945*",
                "work_count": 1146,
                "readable_count": 1146,
                "readable_by_language": {"eng": 5210, "fre": 324, "jpn": 3},
            }
        ],
    },
    {"name": "Absurd", "slug": "absurd", "query": "absurd*", "kind": "genre", "subgenres": []},
]


PICKED_COVERS = {"horror": [10, 11, 12, 13], "history": [20, 21, 22], "absurd": [30, 31, 32]}

FEATURED = home.home_genres.FEATURED
TRENDING_QUERY = home.home_genres.solr_query(FEATURED)


class TestGenreTiles:
    """The stacks' tiles: the vocabulary's genres with hand-picked covers, led by Featured."""

    def tiles(self, picked=PICKED_COVERS, trending_covers=(1, 2, 3), marc="eng"):
        with (
            patch.object(home.home_genres, "load_home_genres", return_value=TILE_GENRES),
            patch.object(home.home_genres, "load_tile_covers", return_value=picked),
        ):
            return home.get_genre_tiles(trending_covers and list(trending_covers), marc)

    def test_tiles_fan_three_picked_covers(self):
        genres = self.tiles()
        assert [g["slug"] for g in genres] == ["featured", "horror", "history", "absurd"]
        assert genres[1]["covers"] == [10, 11, 12]

    def test_featured_leads_with_live_covers(self):
        """Featured leads, with live covers even when it has hand-picked ones."""
        featured = self.tiles(picked={**PICKED_COVERS, "featured": [40, 41, 42]}, trending_covers=[7, 8, 9])[0]
        assert (featured["slug"], featured["kind"], featured["covers"]) == ("featured", "featured", [7, 8, 9])

    @pytest.mark.parametrize("trending_covers", [[], None], ids=["no trending data", "solr down"])
    def test_featured_falls_back_to_picked_covers(self, trending_covers):
        genres = self.tiles(picked={**PICKED_COVERS, "featured": [40, 41, 42]}, trending_covers=trending_covers)
        assert (genres[0]["slug"], genres[0]["covers"]) == ("featured", [40, 41, 42])

    def test_featured_without_any_covers_still_gets_a_tile(self):
        genres = self.tiles(trending_covers=[])
        assert (genres[0]["slug"], genres[0]["covers"]) == ("featured", [])

    @pytest.mark.asyncio
    async def test_featured_tile_covers_come_from_its_row_query(self):
        await async_cache.cache.clear()
        await async_cache.local_cache.clear()
        docs = [{"cover_i": 5}, {}, {"cover_i": 6}, {"cover_i": 7}, {"cover_i": 8}]
        with patch.object(home, "work_search_async", new=AsyncMock(return_value={"docs": docs})) as search:
            assert await home.get_featured_tile_covers() == [5, 6, 7]
        query, kwargs = search.call_args.args[0], search.call_args.kwargs
        assert (query["q"], query["has_fulltext"], kwargs["sort"]) == (TRENDING_QUERY, "true", "trending")

    def test_no_picked_covers_no_tile(self):
        genres = self.tiles(picked={"horror": [10, 11, 12]})
        assert [g["slug"] for g in genres] == ["featured", "horror"]

    def test_names_are_localized(self):
        with (
            patch.object(home.home_genres, "subject_tile_labels", return_value={"history": "Histoire"}),
            patch.object(home.home_genres, "subgenre_labels", return_value={"world-war-ii": "Seconde Guerre mondiale"}),
        ):
            genres = self.tiles(marc="fre")
        assert [g["name"] for g in genres] == ["Featured", "Horror", "Histoire", "Absurd"]
        assert [s["name"] for s in genres[2]["subgenres"]] == ["Seconde Guerre mondiale"]

    def test_thin_subgenre_rows_are_dropped_per_page_language(self):
        assert self.tiles(marc="jpn")[2]["subgenres"] == []

    def test_picked_covers_file_covers_the_tiles(self):
        """Every tile has picked covers; the file may also hold covers for genres waiting on subgenres."""
        picked = home.home_genres.load_tile_covers()
        slugs = {g["slug"] for g in home.home_genres.load_home_genres()} | {FEATURED["slug"]}
        assert slugs <= set(picked)
        assert all(len(covers) == home.GENRE_TILE_COVERS for covers in picked.values())

    def test_a_genre_without_subgenres_gets_no_tile(self):
        def node(slug, readable_count, *subgenres):
            return {"name": slug.title(), "slug": slug, "query": f"{slug}*", "readable_count": readable_count, "subgenres": list(subgenres)}

        data = {
            "genres": [
                node("horror", 5000, node("gothic", 249)),
                node("western", 6873),
                node("drama", 13079, node("melodrama", 7)),
            ],
            "subjects": [],
        }
        with patch.object(home.home_genres, "GENRES_JSON_PATH", Mock(read_text=Mock(return_value=json.dumps(data)))):
            home.home_genres.load_home_genres.cache_clear()
            try:
                assert [g["slug"] for g in home.home_genres.load_home_genres()] == ["horror"]
            finally:
                home.home_genres.load_home_genres.cache_clear()


class TestCachedInputs:
    @pytest_asyncio.fixture(autouse=True)
    async def empty_cache(self):
        await async_cache.cache.clear()
        await async_cache.local_cache.clear()

    @pytest.mark.asyncio
    async def test_a_failure_is_not_retried_by_every_visitor(self):
        with patch.object(home, "work_search_async", side_effect=RuntimeError("solr down")) as mock:
            assert [await home.get_featured_tile_covers() for _ in range(3)] == [None] * 3
        assert mock.call_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("answer", "covers"), [({"return_value": {"docs": [{"cover_i": 5}]}}, [5]), ({"side_effect": RuntimeError("solr down")}, None)], ids=["working", "down"]
    )
    async def test_later_visitors_do_not_read_the_shared_cache(self, answer, covers):
        """Above all while a source is down, when every visitor would wait on it."""
        with patch.object(home, "work_search_async", new=AsyncMock(**answer)):
            assert await home.get_featured_tile_covers() == covers
        await async_cache.cache.clear()
        with patch.object(home, "work_search_async", side_effect=AssertionError("looked up again")) as mock:
            assert await home.get_featured_tile_covers() == covers
        mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_failed_refresh_keeps_the_last_good_value(self):
        with patch.object(home, "work_search_async", new=AsyncMock(return_value={"docs": [{"cover_i": 5}]})):
            assert await home.get_featured_tile_covers() == [5]
        # Two days on, the value is due a refresh, and the one-minute cache under it has expired.
        async for key in async_cache.cache.scan("*get_featured_tile_covers*"):
            if key.startswith("early:"):
                expired_at, value = await async_cache.cache.get(key)
                await async_cache.cache.set(key, [expired_at - dt.timedelta(days=2), value], expire=60)
            else:
                await async_cache.cache.delete(key)
        await async_cache.local_cache.clear()
        with patch.object(home, "work_search_async", side_effect=RuntimeError("solr down")) as mock:
            assert await home.get_featured_tile_covers() == [5]
            await asyncio.sleep(0.05)
            assert await home.get_featured_tile_covers() == [5]
        assert mock.call_count == 1


def language(code, *iso_639_1, **fields):
    return {"key": f"/languages/{code}", "code": code, **({"identifiers": {"iso_639_1": list(iso_639_1)}} if iso_639_1 else {}), **fields}


class TestMarcCodes:
    """The awaited stand-in for convert_iso_to_marc() on the home page."""

    @pytest_asyncio.fixture(autouse=True)
    async def empty_cache(self):
        await async_cache.cache.clear()
        await async_cache.local_cache.clear()

    @pytest.mark.asyncio
    async def test_maps_like_convert_iso_to_marc(self):
        languages = [
            language("scr", "hr", deprecated=True),
            {"key": "/languages/nocode", "identifiers": {"iso_639_1": ["xx"]}},
            language("hrv", "hr"),
            language("fre", "fr"),
            language("frm", "fr"),
            language("yue"),
            {**language("cmn"), "identifiers": {"iso_639_1": []}},
        ]
        with patch.object(home, "latest_data_of_type", new=AsyncMock(return_value=languages)) as read:
            assert await home.get_marc_codes() == {"hr": "hrv", "fr": "fre"}
            assert await home.get_marc_codes() == {"hr": "hrv", "fr": "fre"}
        read.assert_awaited_once_with("/type/language")

    @pytest.mark.asyncio
    async def test_a_failed_read_is_retried_soon_but_not_by_every_visitor(self):
        with patch.object(home, "latest_data_of_type", side_effect=ConnectionError("db down")) as read:
            assert [await home.get_shelf_marc() for _ in range(3)] == [None] * 3
        assert read.call_count == 1
        async for key in async_cache.local_cache.scan("*get_marc_codes*"):
            assert await async_cache.local_cache.get_expire(key) <= 60
            # A minute on.
            await async_cache.local_cache.delete(key)
        with patch.object(home, "latest_data_of_type", new=AsyncMock(return_value=[language("eng", "en")])):
            assert await home.get_shelf_marc() == "eng"

    @pytest.mark.asyncio
    async def test_a_slow_read_does_not_hang_the_page(self, monkeypatch):
        timeout = asyncio.timeout
        monkeypatch.setattr(home.asyncio, "timeout", lambda seconds: timeout(0.01))

        async def never(type_key):
            await asyncio.Event().wait()

        with patch.object(home, "latest_data_of_type", never):
            assert await home.get_marc_codes() is None


def test_parse_blog_feed():
    items = "".join(
        f"<item><title>Post {i} &amp; more</title><link>https://blog.openlibrary.org/{i}</link><pubDate>Sat, 01 Jan 2011 10:00:00 +0000</pubDate></item>"
        for i in range(5)
    )
    posts = home.parse_blog_feed(f'<?xml version="1.0" encoding="UTF-8"?><rss><channel>{items}</channel></rss>')
    assert len(posts) == home.BLOG_POSTS_SHOWN
    assert posts[0] == {"title": "Post 0 & more", "link": "https://blog.openlibrary.org/0", "pubdate": dt.datetime(2011, 1, 1, 10)}


class TestShelfLanguage:
    """Shelves filter to the UI language when it's populated; subgenre rows must still be worth a row in it."""

    def marc(self, lang):
        with (
            patch("openlibrary.plugins.upstream.utils.convert_iso_to_marc", side_effect={"en": "eng", "es": "spa", "la": "lat", "pt": "por"}.get),
            patch("openlibrary.plugins.upstream.utils.get_populated_languages", return_value={"eng", "spa", "lat"}),
        ):
            return home.home_genres.language_marc(lang)

    def test_populated_languages_filter_except_latin(self):
        assert (self.marc("en"), self.marc("es"), self.marc("la"), self.marc("pt"), self.marc(None)) == ("eng", "spa", None, None, "eng")

    def test_subgenre_rows_need_books_in_the_language(self):
        def sub(slug, **by_language):
            return {"name": slug, "slug": slug, "query": slug, "work_count": 99, "readable_count": 99, "readable_by_language": by_language}

        genre = {**TILE_GENRES[0], "subgenres": [sub("a", eng=25, spa=10), sub("b", eng=19, spa=7), sub("c", eng=500, spa=0)]}
        rows = lambda marc: [s["slug"] for s in home.home_genres.subgenres_for(genre, marc)]  # noqa: E731
        assert rows(None) == ["a", "b", "c"]
        assert rows("eng") == ["a", "c"]  # English keeps the 20 bar
        assert rows("spa") == ["a"]  # other languages: 8

    def test_rows_without_language_counts_fall_back_to_the_overall_count(self):
        genre = {**TILE_GENRES[0], "subgenres": [{"name": "x", "slug": "x", "query": "x", "work_count": 30, "readable_count": 30}]}
        assert [s["slug"] for s in home.home_genres.subgenres_for(genre, "spa")] == ["x"]


class TestFeaturedStack:
    """The Featured stack isn't in the vocabulary: its rows are whole clauses across every genre."""

    def test_is_found_by_slug_but_not_a_vocabulary_genre(self):
        assert home.home_genres.find_genre("featured") is FEATURED
        assert "featured" not in {g["slug"] for g in home.home_genres.load_home_genres()}

    def test_query_is_the_clause_itself(self):
        assert home.home_genres.solr_query(FEATURED) == "trending_score_hourly_sum:[1 TO *] AND readinglog_count:[4 TO *]"
        assert (
            home.home_genres.search_url(FEATURED)
            == "/search?q=trending_score_hourly_sum%3A%5B1+TO+%2A%5D+AND+readinglog_count%3A%5B4+TO+%2A%5D&sort=trending&has_fulltext=true"
        )

    def test_name_is_translated(self):
        with patch.object(home.home_genres, "_", side_effect=lambda text: f"<{text}>"):
            assert home.home_genres.display_name(FEATURED) == "<Featured>"

    def test_rows_are_distinct_signals_with_their_own_sort(self):
        """Each row is a whole clause with its own order, not a subject within Featured; What's new starts last year."""
        rows = {s["slug"]: s for s in FEATURED["subgenres"]}
        assert list(rows) == ["whats-new", "books-we-love", "classics", "most-wanted"]
        assert [s["sort"] for s in rows.values()] == ["new", "random.daily", "trending", "want_to_read"]
        with patch.object(home.home_genres, "datetime") as now:
            now.now.return_value.year = 2026
            assert home.home_genres.solr_query(rows["whats-new"], FEATURED) == "first_publish_year:[2025 TO *] AND readinglog_count:[2 TO *]"
        assert home.home_genres.solr_query(rows["most-wanted"], FEATURED) == "want_to_read_count:[10 TO *]"
        assert "subject_key" not in home.home_genres.search_url(rows["most-wanted"], parent=FEATURED)

    def test_rows_show_in_every_language(self):
        """The rows have no per-language counts; the thin-row rule is for vocabulary subgenres."""
        assert home.home_genres.subgenres_for(FEATURED, "spa") == FEATURED["subgenres"]

    def test_row_names_are_translated(self):
        with patch.object(home.home_genres, "_", side_effect=lambda text: f"<{text}>"):
            assert [home.home_genres.subgenre_name(s) for s in FEATURED["subgenres"]] == ["<What's new>", "<Books we love>", "<Classics>", "<Most wanted>"]


class Test_format_book_data:
    def test_all(self, mock_site, mock_ia):
        mock_site.quicksave("/books/OL1M", "/type/edition", title="Foo")
        mock_site.quicksave("/works/OL1W", "/type/work", title="Foo")

    def test_authors(self, mock_site, mock_ia):
        mock_site.quicksave("/authors/OL1A", "/type/author", name="A1")
        mock_site.quicksave("/authors/OL2A", "/type/author", name="A2")
        mock_site.quicksave(
            "/works/OL1W",
            "/type/work",
            title="Foo",
            authors=[{"author": {"key": "/authors/OL2A"}}],
        )

        book = mock_site.quicksave("/books/OL1M", "/type/edition", title="Foo")
        assert format_book_data(book)["authors"] == []

        # when there is no work and authors, the authors field must be picked from the book
        book = mock_site.quicksave(
            "/books/OL1M",
            "/type/edition",
            title="Foo",
            authors=[{"key": "/authors/OL1A"}],
        )
        assert format_book_data(book)["authors"] == [{"key": "/authors/OL1A", "name": "A1"}]

        # when there is work, the authors field must be picked from the work
        book = mock_site.quicksave(
            "/books/OL1M",
            "/type/edition",
            title="Foo",
            authors=[{"key": "/authors/OL1A"}],
            works=[{"key": "/works/OL1W"}],
        )
        assert format_book_data(book)["authors"] == [{"key": "/authors/OL2A", "name": "A2"}]


@pytest.mark.asyncio
async def test_a_blog_failure_is_served_while_the_feed_is_retried(monkeypatch):
    await async_cache.cache.clear()
    await async_cache.local_cache.clear()
    monkeypatch.setattr(home, "get_blog_client", lambda: AsyncMock(get=AsyncMock(side_effect=RuntimeError("feed down"))))
    assert await home.get_blog_posts() is None
    async for key in async_cache.cache.scan("*home.blog_posts.latest_attempt*"):
        if key.startswith("early:"):
            refresh_at, value = await async_cache.cache.get(key)
            await async_cache.cache.set(key, [refresh_at - dt.timedelta(hours=2), value], expire=60)
    await async_cache.local_cache.clear()

    retried = asyncio.Event()

    async def hang(url):
        retried.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(home, "get_blog_client", lambda: AsyncMock(get=hang))
    async with asyncio.timeout(1):
        assert await home.get_blog_posts() is None
        await retried.wait()
