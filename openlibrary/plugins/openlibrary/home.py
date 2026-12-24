"""Controller for home page."""

import asyncio
import logging
import random
import xml.etree.ElementTree as ET
from datetime import datetime

import web
from cashews import NOT_NONE

from infogami import config  # noqa: F401 side effects may be needed
from infogami.utils import delegate
from openlibrary.core import admin, async_cache, cache, env
from openlibrary.core.helpers import commify
from openlibrary.core.infobase_async import latest_data_of_type
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary import home_genres
from openlibrary.plugins.upstream.utils import (
    convert_iso_to_marc,
    get_populated_languages,
)
from openlibrary.plugins.worksearch import search, subjects
from openlibrary.plugins.worksearch.code import work_search_async
from openlibrary.utils import dateutil, server_timing
from openlibrary.utils.async_utils import cache_per_event_loop
from openlibrary.utils.request_context import caching_prethread, get_request_lang, set_context_from_legacy_web_py

logger = logging.getLogger("openlibrary.home")


# The page's slow inputs are cached for every visitor, so they must not depend on the request. `early` serves the last good
# value while one caller refreshes it. The locked cache under it lets one caller fetch at a time, and remembers a
# failure (None) for its ttl, which NOT_NONE keeps from replacing the good value.
#
# local_cache on top answers nearly every page view, failures included. Without it, while a source is down with no good
# value left, every page view takes the shared lock just to read the remembered failure, and pods queue for it 200ms at a time.
#
# A cold cache holds up the page for as long as its slowest input, hence the timeouts.
BLOG_FEED_URL = "https://blog.openlibrary.org/feed/"
BLOG_POSTS_SHOWN = 3

get_blog_client = cache_per_event_loop(lambda: server_timing.timed_async_client("blog-feed", timeout=3, follow_redirects=True))


@async_cache.local_cache.early(ttl="10m", early_ttl="1m")
@async_cache.cache.early(ttl="7d", early_ttl="1d", condition=NOT_NONE)
@async_cache.cache(ttl="1h", lock=True, lock_check_interval=0.2)
async def get_blog_posts() -> list[dict] | None:
    """The latest posts on the Open Library blog, newest first, or None if it can't be read."""
    try:
        async with asyncio.timeout(3):
            response = await get_blog_client().get(BLOG_FEED_URL)
        response.raise_for_status()
        return parse_blog_feed(response.text)
    except Exception:
        logger.exception("Could not read the blog feed")
        return None


def parse_blog_feed(feed: str) -> list[dict]:
    return [
        {
            "title": item.findtext("title"),
            "link": item.findtext("link"),
            "pubdate": datetime.strptime(item.findtext("pubDate") or "", "%a, %d %b %Y %H:%M:%S +0000"),
        }
        for item in ET.fromstring(feed).findall(".//item")[:BLOG_POSTS_SHOWN]
    ]


# The stats card (home/library_row.html.jinja): four of admin.get_stats's series,
# each summed over the last 28 days, with a sparkline of the 7-day average drawn in a 120x28 box
# and the change from its first point to its last.
LIBRARY_STATS_DAYS = 28
SMOOTHING_DAYS = 7
# The card's 28 days, plus the six before them so its first day has a full 7-day average.
LIBRARY_STATS_WINDOW = LIBRARY_STATS_DAYS + SMOOTHING_DAYS - 1
SPARKLINE_WIDTH = 120
SPARKLINE_HEIGHT = 28


def compact_number(n: int) -> str:
    """1234 -> "1.2K", 96400 -> "96K", 1200000 -> "1.2M"; under a thousand, the number itself."""
    for threshold, suffix in ((1_000_000, "M"), (1_000, "K")):
        if n >= threshold:
            value = n / threshold
            text = f"{value:.1f}" if value < 10 else f"{value:.0f}"
            if "." in text:
                text = text.rstrip("0").rstrip(".")
            return text + suffix
    return commify(n)


def rolling_average(values: list[int], window: int = 7) -> list[float]:
    """Trailing average of each day and the `window - 1` before it, which irons out the weekend
    dip so the line shows the trend. Zeros are days with no count: left out of each average,
    and a day whose whole window is empty stays 0."""
    averages = []
    for i in range(len(values)):
        days = [v for v in values[max(0, i - window + 1) : i + 1] if v]
        averages.append(sum(days) / len(days) if days else 0)
    return averages


def sparkline_points(values: list[float], width: int = SPARKLINE_WIDTH, height: int = SPARKLINE_HEIGHT, pad: int = 2, min_span: float = 0.12) -> str:
    """SVG polyline points for the daily values, oldest first. The scale tops out at the peak and
    spans at least `min_span` of it, so a rise of 12% or more fills the box and a percent or two stays a ripple.
    Zeros are days with no count and are skipped, not drawn."""
    present = [v for v in values if v]
    if not present:
        return ""
    high = max(present)
    low = min(*present, high * (1 - min_span))
    step = (width - 2 * pad) / max(len(values) - 1, 1)
    return " ".join(f"{pad + i * step:.1f},{pad + (height - 2 * pad) * (high - value) / (high - low):.1f}" for i, value in enumerate(values) if value)


def percent_change(line: list[float]) -> int | None:
    """Change from the first point of the sparkline to its last: the 7-day average at the start of
    the window against the one ending today, so the figure always agrees with the line."""
    present = [v for v in line if v]
    if len(present) < 2:
        return None
    return round((present[-1] - present[0]) / present[0] * 100)


LIBRARY_STATS_SERIES = ("members", "loans", "catalog_edits", "human_edits", "list_edits", "lists")


def read_library_counts(stats: dict[str, admin.Stats]) -> dict[str, list[int]]:
    """The daily counts of each series the card can use, oldest first."""
    return {
        # Graphite reports days it has no data for (often today) as None or 0.
        key: [int(count or 0) for _day, count in stat.get_counts(LIBRARY_STATS_WINDOW)]
        for key in LIBRARY_STATS_SERIES
        # A count the stats script began writing part-way through the window would add up to a fraction of a month.
        if (stat := stats.get(key)) and stat.has_counts(LIBRARY_STATS_WINDOW)
    }


@async_cache.local_cache.early(ttl="10m", early_ttl="1m")
@async_cache.cache.early(ttl="7d", early_ttl="5m", condition=NOT_NONE)
@async_cache.cache(ttl="1m", lock=True, lock_check_interval=0.2)
async def get_library_counts() -> dict[str, list[int]] | None:
    """read_library_counts() of the current stats, or None if they can't be read."""
    try:
        # Longer than Graphite's own timeout, so that losing Graphite costs only the loans.
        async with asyncio.timeout(6):
            stats = await admin.get_stats_async(ndays=LIBRARY_STATS_WINDOW, use_mock_data=env.get_ol_env().LOCAL_DEV)
        return read_library_counts(stats)
    except Exception:
        logger.exception("Could not read the library stats")
        return None


def get_library_stats(library_counts: dict[str, list[int]] | None) -> list[dict]:
    """The card's metrics, in reading order. A series with nothing in the window is left off
    rather than shown as zero."""
    if not library_counts:
        return []

    def metric(key, label, href):
        if not (counts := library_counts.get(key)):
            return None
        line = rolling_average(counts, SMOOTHING_DAYS)[-LIBRARY_STATS_DAYS:]
        if total := sum(counts[-LIBRARY_STATS_DAYS:]):
            return {
                "label": label,
                "value": compact_number(total),
                "href": href,
                "points": sparkline_points(line),
                "change": percent_change(line),
            }
        return None

    series = [
        metric("members", _("New Members"), "/stats"),
        metric("loans", _("Books Read"), "/subjects/in_library#ebooks=true"),
        # Catalog edits (human edits minus signups) and list edits are newer daily counts. Until the
        # docs carry a full window of them, the older series stand in, so the card never sums or
        # compares across the change.
        metric("catalog_edits", _("Catalog Edits"), "/recentchanges") or metric("human_edits", _("Catalog Edits"), "/recentchanges"),
        metric("list_edits", _("Lists Updated"), "/lists") or metric("lists", _("Lists Created"), "/lists"),
    ]
    return [m for m in series if m]


@cache.memoize(
    key=lambda count, language=None: f"home.random_book.{language or 'all'}",
    expires=dateutil.HALF_HOUR_SECS,
)
def get_random_borrowable_ebook_keys(count: int, language: str | None = None) -> list[str]:
    solr = search.get_solr()
    query = "type:edition AND ebook_access:[borrowable TO *]"
    if language:
        query += f" AND language:{language}"
    docs = solr.select(
        query,
        fields=["key"],
        rows=count,
        sort=f"random_{random.random()} desc",
        request_label="RANDOM_BOOK",
    )["docs"]
    return [doc["key"] for doc in docs]


class random_book(delegate.page):
    path = "/random"

    def GET(self):
        # Get user's language preference
        user_lang = None
        web_lang = web.ctx.lang or "en"
        marc_lang = convert_iso_to_marc(web_lang)

        # Only filter by language if it's a populated language
        if marc_lang and marc_lang in get_populated_languages():
            user_lang = marc_lang

        keys = get_random_borrowable_ebook_keys(1000, language=user_lang)
        raise web.seeother(random.choice(keys))


def get_featured_subjects():
    """The subject list behind the OPDS catalog's navigation (api.py)."""
    # web.ctx must be initialized as it won't be available to the background thread.
    if "env" not in web.ctx:
        delegate.fakeload()
        set_context_from_legacy_web_py()

    FEATURED_SUBJECTS = [
        {
            "key": "/subjects/art",
            "presentable_name": _("Art"),
            "emoji": "🎨",
        },
        {
            "key": "/subjects/science_fiction",
            "presentable_name": _("Science Fiction"),
            "emoji": "👽",
        },
        {
            "key": "/subjects/fantasy",
            "presentable_name": _("Fantasy"),
            "emoji": "🧙‍♂️",
        },
        {
            "key": "/subjects/biographies",
            "presentable_name": _("Biographies"),
            "emoji": "📖",
        },
        {
            "key": "/subjects/recipes",
            "presentable_name": _("Recipes"),
            "emoji": "🍳",
        },
        {
            "key": "/subjects/romance",
            "presentable_name": _("Romance"),
            "emoji": "❤️",
        },
        {
            "key": "/subjects/textbooks",
            "presentable_name": _("Textbooks"),
            "emoji": "📚",
        },
        {
            "key": "/subjects/children",
            "presentable_name": _("Children"),
            "emoji": "👶",
        },
        {
            "key": "/subjects/history",
            "presentable_name": _("History"),
            "emoji": "📜",
        },
        {
            "key": "/subjects/medicine",
            "presentable_name": _("Medicine"),
            "emoji": "💊",
        },
        {
            "key": "/subjects/religion",
            "presentable_name": _("Religion"),
            "emoji": "✝️",
        },
        {
            "key": "/subjects/mystery_and_detective_stories",
            "presentable_name": _("Mystery and Detective Stories"),
            "emoji": "🕵️‍♂️",
        },
        {
            "key": "/subjects/plays",
            "presentable_name": _("Plays"),
            "emoji": "🎭",
        },
        {
            "key": "/subjects/music",
            "presentable_name": _("Music"),
            "emoji": "🎶",
        },
        {
            "key": "/subjects/science",
            "presentable_name": _("Science"),
            "emoji": "🔬",
        },
    ]
    return [{**subject, **(subjects.get_subject(subject["key"], limit=0, request_label="FEATURED_SUBJECTS") or {})} for subject in FEATURED_SUBJECTS]


def get_cached_featured_subjects():
    return cache.background_memoize(
        get_featured_subjects,
        f"home.featured_subjects.{web.ctx.lang}",
        timeout=dateutil.HOUR_SECS,
        prethread=caching_prethread(),
    )()


GENRE_TILE_COVERS = 3


@async_cache.local_cache.early(ttl="10m", early_ttl="1m")
@async_cache.cache.early(ttl="7d", early_ttl="1d", condition=NOT_NONE)
@async_cache.cache(ttl="1m", lock=True, lock_check_interval=0.2)
async def get_featured_tile_covers() -> list[int] | None:
    """Covers for the Featured tile: its Trending row, live, unlike the other tiles' hand-picked ones. None if Solr can't be reached."""
    try:
        async with asyncio.timeout(3):
            results = await work_search_async(
                {"q": home_genres.solr_query(home_genres.FEATURED), "has_fulltext": "true"},
                sort="trending",
                fields="cover_i",
                limit=GENRE_TILE_COVERS * 2,
                facet=False,
                request_label="BOOK_CAROUSEL",
            )
    except Exception:
        logger.exception("Could not find covers for the Featured tile")
        return None
    return [doc["cover_i"] for doc in results.get("docs", []) if doc.get("cover_i")][:GENRE_TILE_COVERS]


@async_cache.local_cache.early(ttl="1d", early_ttl="1h", condition=NOT_NONE)
@async_cache.local_cache(ttl="1m", lock=True, lock_check_interval=0.05)
async def get_marc_codes() -> dict[str, str] | None:
    """ISO 639-1 code -> MARC code, as convert_iso_to_marc() maps them, or None if the languages can't be read."""
    try:
        async with asyncio.timeout(3):
            languages = await latest_data_of_type("/type/language")
    except Exception:
        logger.exception("Could not read the languages; showing every subgenre")
        return None
    codes: dict[str, str] = {}
    for language in languages:
        iso_codes = (language.get("identifiers") or {}).get("iso_639_1")
        if iso_codes and language.get("code") and not language.get("deprecated"):
            codes.setdefault(iso_codes[0], language["code"])
    return codes


async def get_shelf_marc() -> str | None:
    """home_genres.language_marc() for the reader's language, without blocking the event loop."""
    codes = await get_marc_codes()
    return home_genres.shelf_marc((codes or {}).get(get_request_lang()))


def get_genre_tiles(featured_covers: list[int] | None, marc: str | None) -> list[dict]:
    """Tiles for home/browse_stacks.html.jinja, Featured first. A genre without picked covers gets no tile.

    :param featured_covers: the Featured tile's live covers; without any (Solr is down, or a dev index has no trending data) it uses picked ones
    :param marc: the language to show subgenres for, from get_shelf_marc()
    """
    picked = home_genres.load_tile_covers()
    covers = {**picked, home_genres.FEATURED["slug"]: featured_covers or picked.get(home_genres.FEATURED["slug"], [])}
    return [
        {
            **genre,
            "name": home_genres.display_name(genre),
            "subgenres": [{**s, "name": home_genres.subgenre_name(s)} for s in home_genres.subgenres_for(genre, marc)],
            "covers": covers[genre["slug"]][:GENRE_TILE_COVERS],
        }
        for genre in [home_genres.FEATURED, *(g for g in home_genres.load_home_genres() if picked.get(g["slug"]))]
    ]


def setup():
    pass
