"""Language pages"""

import asyncio
import functools
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, override

import web

from openlibrary.core import async_cache
from openlibrary.core.infobase_async import latest_data_of_type

from . import search, subjects

if TYPE_CHECKING:
    from icu import Collator

logger = logging.getLogger("openlibrary.worksearch")


@functools.cache
def _get_collator(lang: str) -> Collator:
    from icu import Collator, Locale

    collator = Collator.createInstance(Locale(lang))
    collator.setStrength(Collator.PRIMARY)
    return collator


async def get_top_languages(
    limit: int,
    user_lang: str,
    sort: Literal["count", "name", "ebook_edition_count"] = "count",
) -> list[web.storage]:
    summary = await get_language_summary()
    available_edition_counts = dict(summary["ebook"])
    results = []
    for lang_key, count in summary["work"]:
        # Like get_language_name, a language infobase doesn't know is named by its key.
        name, translations = summary["names"].get(lang_key, (lang_key, {}))
        results.append(
            web.storage(
                name=translations.get(user_lang) or name,
                key=lang_key,
                marc_code=lang_key.split("/")[-1],
                count=count,
                ebook_edition_count=available_edition_counts.get(lang_key, 0),
            )
        )
    if sort == "name":
        collator = _get_collator(user_lang or "en")
        results.sort(key=lambda x: collator.getSortKey(x.name or ""))
    else:
        results.sort(key=lambda x: x[sort], reverse=sort in ("count", "ebook_edition_count"))
    return results[:limit]


# Kept in each process, not Valkey: only a few processes serve it, so each recomputing hourly costs Solr
# little. Once an hour old it is refreshed in the background while requests keep getting the cached value,
# so the Solr queries never run for every request at once (#14427).
@async_cache.local_cache.early(ttl="2h", early_ttl="1h")
async def get_language_summary() -> dict[str, Any]:
    """The language counts, and each language's ``(name, {ui_lang: translated_name})``, read without Valkey or infobase."""
    work_counts, ebook_counts, languages = await asyncio.gather(
        get_all_language_counts("work"),
        get_all_language_counts("edition", ebook_access="borrowable"),
        latest_data_of_type("/type/language"),
    )
    names = {
        lang["key"]: (lang.get("name"), {ui_lang: values[0] for ui_lang, values in (lang.get("name_translated") or {}).items() if values})
        for lang in languages
        if not lang.get("deprecated")
    }
    return {"work": work_counts, "ebook": ebook_counts, "names": names}


async def get_all_language_counts(
    solr_type: Literal["work", "edition"],
    ebook_access: str | None = None,
) -> list[tuple[str, int]]:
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
