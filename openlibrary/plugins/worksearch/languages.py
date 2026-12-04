"""Language pages"""

import functools
import logging
from dataclasses import dataclass
from typing import Literal, override

import web
from icu import Collator, Locale
from markupsafe import escape

from infogami.utils import delegate
from openlibrary.core import cache
from openlibrary.core.helpers import commify
from openlibrary.core.jinja import render_jinja_template
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import get_language_name
from openlibrary.utils.async_utils import async_bridge

from . import search, subjects

logger = logging.getLogger("openlibrary.worksearch")


@functools.cache
def _get_collator(lang: str) -> Collator:
    collator = Collator.createInstance(Locale(lang))
    collator.setStrength(Collator.PRIMARY)
    return collator


async def get_top_languages(
    limit: int,
    user_lang: str,
    sort: Literal["count", "name", "ebook_edition_count"] = "count",
) -> list[web.storage]:
    available_edition_counts = dict(await get_all_language_counts("edition", ebook_access="borrowable"))
    results = [
        web.storage(
            name=get_language_name(lang_key, user_lang),
            key=lang_key,
            marc_code=lang_key.split("/")[-1],
            count=count,
            ebook_edition_count=available_edition_counts.get(lang_key, 0),
        )
        for (lang_key, count) in await get_all_language_counts("work")
    ]
    if sort == "name":
        collator = _get_collator(user_lang or "en")
        results.sort(key=lambda x: collator.getSortKey(x.name or ""))
    else:
        results.sort(key=lambda x: x[sort], reverse=sort in ("count", "ebook_edition_count"))
    return results[:limit]


@cache.memoize("memcache", key="get_all_language_counts", expires=60 * 60)
async def get_all_language_counts(
    solr_type: Literal["work", "edition"],
    ebook_access: str | None = None,
) -> list[tuple[str, int]]:
    from . import search

    ebook_access_query = ""
    if ebook_access:
        ebook_access_query = f" AND ebook_access:[{ebook_access} TO *]"

    result = await search.get_solr().select_async(
        f"type:{solr_type} {ebook_access_query}",
        rows=0,
        facets=["language"],
        # There should be <500
        # See https://openlibrary.org/query.json?type=/type/language&limit=1000
        facet_limit=1_000,
        _timeout=30,  # This query can be rather slow
        _pass_time_allowed=False,  # Let this long-running query complete solr-side
        request_label="LANGUAGE_COUNTS",
    )
    return [(f"/languages/{row.value}", row.count) for row in result["facets"]["language"]]


class index(delegate.page):
    path = "/languages"

    def GET(self):
        sort = web.input(sort="count").sort
        if sort not in ("count", "name", "ebook_edition_count"):
            raise web.badrequest("Invalid sort parameter")

        # Local import: openlibrary.plugins.worksearch.code imports this module during setup.
        from .code import sort_menu

        body = render_jinja_template(
            "languages/index.html.jinja",
            languages=async_bridge.run(get_top_languages(500, user_lang=web.ctx.lang, sort=sort)),
            sort_menu=sort_menu(sort, default_sort="count", scheme="languages"),
            commify=commify,
        )
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("Languages")))

    def is_enabled(self):
        return True


@dataclass
class LanguageEngine(subjects.SubjectEngine):
    name: str = "language"
    key: str = "languages"
    prefix: str = "/languages/"
    facet: str = "language"
    facet_key: str = "language"

    @override
    def normalize_key(self, key):
        return key

    def get_ebook_count(self, name, value, publish_year):
        # Query solr for this publish_year and publish_year combination and read the has_fulltext=true facet
        solr = search.get_solr()
        q = {"language": value}

        if isinstance(publish_year, list):
            q["publish_year"] = tuple(publish_year)  # range
        elif publish_year:
            q["publish_year"] = publish_year

        result = solr.select(q, facets=["has_fulltext"], rows=0)
        counts = {v.value: v.count for v in result["facets"]["has_fulltext"]}
        return counts.get("true")


def setup():
    subjects.SUBJECTS.append(LanguageEngine())
