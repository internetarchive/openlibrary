"""Publisher pages"""

import json
import logging
import re
from dataclasses import dataclass
from typing import override

import web
from markupsafe import escape

from infogami.utils import delegate
from openlibrary.core import cache
from openlibrary.core.helpers import commify
from openlibrary.core.jinja import render_jinja_template
from openlibrary.i18n import gettext as _
from openlibrary.utils.dateutil import DAY_SECS
from openlibrary.utils.solr import Solr

from . import search, subjects

logger = logging.getLogger("openlibrary.worksearch")

# A one-off for one low-traffic field, not the pattern for new autocompletes: publisher names live only as strings on editions,
# so each lookup counts facets over every matching edition. Fields with their own Solr docs (authors, subjects) are far cheaper.

# Shorter than this, a query matches too much of the catalog to count. Three still reaches names like "Tor" and "DAW".
SUGGEST_MIN_CHARS = 3
# Names read from Solr per query, most used first, before they are ranked and cut to the caller's limit.
SUGGEST_POOL = 50
# Solr stops counting after this and returns what it has, so a common word can't hold a search thread for seconds.
SUGGEST_TIME_ALLOWED_MS = 500
# Years are the middle 80% of a name's editions, since a few mistyped dates would otherwise stretch them by centuries.
SUGGEST_YEAR_PERCENTILES = (10, 90)
# With fewer dated editions than this, a single mistyped date still falls inside those percentiles.
SUGGEST_MIN_DATED = 15


class PartialSuggestions(Exception):
    """Solr ran out of time: the rows are still worth showing, but not worth caching for a day."""

    def __init__(self, rows: list[dict]):
        super().__init__("publisher suggestions cut short by timeAllowed")
        self.rows = rows


def normalize_suggest_query(q: str) -> str:
    """The query as the cache keys it: one case, single spaces. Matching ignores case, so the answers are the same."""
    return " ".join(q.split()).casefold()


def suggest_solr_query(q: str) -> str:
    """Editions whose publisher has every word of ``q``. The last word may be half-typed, so it also matches as a prefix;
    it stays as a whole word too, since the field stems ("publishing" is indexed as "publish") and a prefix is not stemmed."""
    words = [Solr.escape(w) for w in re.findall(r"\w+", q)]
    if not words:
        return ""
    *whole, last = words
    return "publisher:(%s)" % " ".join([*whole, f"({last} OR {last}*)"])


def merge_case_variants(names: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """``names`` with those that differ only by case counted together, under the spelling used most."""
    spellings: dict[str, str] = {}
    counts: dict[str, int] = {}
    for name, count in sorted(names, key=lambda pair: -pair[1]):
        folded = name.casefold()
        spellings.setdefault(folded, name)
        counts[folded] = counts.get(folded, 0) + count
    return [(name, counts[folded]) for folded, name in spellings.items()]


def rank_suggestions(q: str, names: list[tuple[str, int]], limit: int) -> list[dict]:
    """``names`` (each with its count) in the order to offer them: the name typed, names that start with it, names with
    a word that starts with it, then the rest; most used first within each."""
    q = normalize_suggest_query(q)

    def tier(name: str) -> int:
        folded = name.casefold()
        if folded == q:
            return 0
        if folded.startswith(q):
            return 1
        return 2 if re.search(rf"\b{re.escape(q)}", folded) else 3

    ranked = sorted(names, key=lambda pair: (tier(pair[0]), -pair[1]))
    return [{"value": name, "count": count} for name, count in ranked[:limit]]


def years_in_use(names: list[str]) -> tuple[dict[str, str], bool]:
    """When each of ``names`` was in use, such as "1951" or a range of two years, leaving out names with too few dated editions;
    and whether Solr ran out of time."""
    if not names:
        return {}, False
    low, high = SUGGEST_YEAR_PERCENTILES
    facets = {
        f"n{i}": {
            "type": "query",
            "q": "{!term f=publisher_facet}" + name,
            "facet": {"years": f"percentile(publish_year,{low},{high})", "dated": "countvals(publish_year)"},
        }
        for i, name in enumerate(names)
    }
    result = search.get_solr().select(
        "publisher_facet:(%s)" % " OR ".join(f'"{Solr.escape(name)}"' for name in names),
        fq="type:edition",
        rows=0,
        json_facet=json.dumps(facets),
        timeAllowed=SUGGEST_TIME_ALLOWED_MS,
        _pass_time_allowed=False,
        request_label="PUBLISHER_AUTOCOMPLETE",
    )
    found = result.get("json_facets", {})
    years = {}
    for i, name in enumerate(names):
        stats = found.get(f"n{i}", {})
        if stats.get("dated", 0) >= SUGGEST_MIN_DATED:
            first, last = (round(year) for year in stats["years"])
            years[name] = str(first) if first == last else f"{first}\u2013{last}"
    return years, result.partial


def _suggest_publishers(q: str, limit: int) -> list[dict]:
    if not (solr_q := suggest_solr_query(q)):
        return []
    result = search.get_solr().select(
        solr_q,
        fq="type:edition",
        facets=["publisher_facet"],
        facet_mincount=1,
        facet_limit=SUGGEST_POOL,
        facet_contains=q,
        facet_contains_ignoreCase="true",
        rows=0,
        timeAllowed=SUGGEST_TIME_ALLOWED_MS,
        _pass_time_allowed=False,
        request_label="PUBLISHER_AUTOCOMPLETE",
    )
    names = [(facet.value, facet.count) for facet in result.get("facets", {}).get("publisher_facet", [])]
    rows = rank_suggestions(q, merge_case_variants(names), limit)
    years, years_partial = years_in_use([row["value"] for row in rows])
    for row in rows:
        row["detail"] = years.get(row["value"], "")
    if result.partial or years_partial:
        raise PartialSuggestions(rows)
    return rows


# A day: publisher counts move slowly, and repeated prefixes are shared by everyone typing them. Stale-while-revalidate.
_cached_suggest_publishers = cache.memcache_memoize(_suggest_publishers, "publishers.suggest", timeout=DAY_SECS)


def suggest_publishers(q: str, limit: int = 8) -> list[dict]:
    """Publisher names for a half-typed ``q``, each as ``{value, count, detail}``: how many editions carry the name, and the years it was in use."""
    q = normalize_suggest_query(q)
    if len(q) < SUGGEST_MIN_CHARS:
        return []
    try:
        return _cached_suggest_publishers(q, limit)
    except PartialSuggestions as e:
        return e.rows


class publishers(subjects.subjects):
    path = "(/publishers/[^/]+)"

    def GET(self, key):
        key = key.replace("_", " ")
        page = subjects.get_subject(
            key,
            details=True,
            request_label="SUBJECT_ENGINE_PAGE",
        )

        if not page or page.work_count == 0:
            web.ctx.status = "404 Not Found"
            body = render_jinja_template("publishers/notfound.html.jinja", key=key)
            return web.template.TemplateResult(__body__=body)

        # Local import: this plugin is imported during web.py's plugin setup.
        from openlibrary.plugins.openlibrary.partials import query_carousel

        body = render_jinja_template("publishers/view.html.jinja", page=page, commify=commify, query_carousel=query_carousel)
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("Publisher: %(name)s", name=page.name)))


class index(delegate.page):
    path = "/publishers"

    def GET(self):
        body = render_jinja_template("publishers/index.html.jinja")
        return web.template.TemplateResult(__body__=body)


class publisher_search(delegate.page):
    path = "/search/publishers"

    def GET(self):
        # Local import: openlibrary.fastapi.search imports this plugin, and this handler is temporary.
        from openlibrary.fastapi.search import publisher_results, publisher_search_query, publisher_search_title

        i = web.input(q="")
        result = search.get_solr().select(**publisher_search_query(i.q))
        body = render_jinja_template(
            "search/publishers.html.jinja",
            q=i.q,
            publishers=publisher_results((result.get("facets") or {}).get("publisher_facet", [])),
        )
        return web.template.TemplateResult(__body__=body, title=escape(publisher_search_title(i.q)))


@dataclass
class PublisherEngine(subjects.SubjectEngine):
    name: str = "publisher"
    key: str = "publishers"
    prefix: str = "/publishers/"
    facet: str = "publisher_facet"
    facet_key: str = "publisher_facet"

    @override
    def normalize_key(self, key):
        return key

    def get_ebook_count(self, name, value, publish_year):
        # Query solr for this publish_year and publish_year combination and read the has_fulltext=true facet
        solr = search.get_solr()
        q = {"publisher_facet": value}

        if isinstance(publish_year, list):
            q["publish_year"] = tuple(publish_year)  # range
        elif publish_year:
            q["publish_year"] = publish_year

        result = solr.select(q, facets=["has_fulltext"], rows=0)
        counts = {v.value: v.count for v in result["facets"]["has_fulltext"]}
        return counts.get("true")


def setup():
    subjects.SUBJECTS.append(PublisherEngine())
