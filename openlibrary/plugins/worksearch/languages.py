"""Language pages"""

import functools
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, override

import web
from cashews import NOT_NONE

from openlibrary.core import async_cache
from openlibrary.core.infobase_async import latest_data_of_type
from openlibrary.utils.solr import SolrUnavailableError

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
    if (summary := await get_language_summary()) is None:
        raise SolrUnavailableError("No language counts are cached yet")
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


# The counts take Solr up to 40 seconds and barely change. See docs/core/caching.md for how this caching works.
# With every translated name the value is about 1 MB, so each process keeps a copy instead of reading it on every request.
@async_cache.local_cache.early(ttl="1d", early_ttl="1h", condition=NOT_NONE)
@async_cache.cache.early(ttl="30d", early_ttl="1d", condition=NOT_NONE)
@async_cache.cache.rate_limit(limit=1, period="5m", action=lambda: None)
async def get_language_summary() -> dict[str, Any] | None:
    """The language counts, and each language's ``(name, {ui_lang: translated_name})``, or None if there are none yet."""
    try:
        # One at a time: each makes Solr count its whole index.
        work_counts = await get_all_language_counts("work")
        ebook_counts = await get_all_language_counts("edition", ebook_access="borrowable")
        names = await get_language_names()
    except Exception:
        logger.exception("Could not count the languages")
        return None
    return {"work": work_counts, "ebook": ebook_counts, "names": names}


async def get_language_names() -> dict[str, tuple[str | None, dict[str, str]]]:
    """Each language's ``(name, {ui_lang: translated_name})`` by key, from the database."""
    return {
        lang["key"]: (lang.get("name"), {ui_lang: values[0] for ui_lang, values in (lang.get("name_translated") or {}).items() if values})
        for lang in await latest_data_of_type("/type/language")
        if not lang.get("deprecated")
    }


async def get_languages_without_counts(user_lang: str) -> list[web.storage]:
    """Every language by name, for when Solr can't count them."""
    languages = [web.storage(name=translations.get(user_lang) or name, key=key) for key, (name, translations) in (await get_language_names()).items()]
    collator = _get_collator(user_lang)
    return sorted(languages, key=lambda lang: collator.getSortKey(lang.name))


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
        _timeout=60,  # This query can be rather slow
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
