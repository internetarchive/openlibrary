"""Alternate-language links for ``/type/i18n_page`` docs.

An i18n page is a stub: its text lives in sibling docs keyed ``<key>.<lang>``,
so ``/subjects`` holds nothing of its own and ``/subjects.es`` holds the Spanish
copy. ``get_i18n_page`` (``infogami/core/db.py``) picks one from ``web.ctx.lang``,
which ``?lang=`` sets. One path therefore serves several languages, which is the
case ``rel="alternate" hreflang`` exists to describe.

The alternates point at ``?lang=`` rather than at the ``<key>.<lang>`` doc.
Search engines only honour an hreflang set when every URL in it returns the same
set, and ``?lang=`` renders through the i18n page -- and so through these links
-- while ``/subjects.es`` renders as an ordinary page with no links of its own.
"""

from __future__ import annotations

import re

import web

from infogami.utils.view import public
from openlibrary.core import cache
from openlibrary.utils import dateutil
from openlibrary.utils.request_context import site

# Sibling keys are hand-authored and a couple are malformed: /tour.en.en and
# /about/catalog.en.en both exist in production. An hreflang a crawler cannot
# parse is worse than no hreflang, so only language-shaped suffixes are emitted.
LANG_TAG_RE = re.compile(r"^[a-z]{2,3}(-[a-zA-Z]{2,4})?$")

# A "key~" match is a SQL LIKE, so "/help.*" also matches "/help.es/anything".
# The whole site has 74 translation docs across 35 i18n pages, the largest being
# /subjects with 7, so this is a sanity ceiling rather than a page size.
MAX_TRANSLATIONS = 100


def get_translations_uncached(key: str) -> list[str]:
    """Sorted language tags that have a ``<key>.<lang>`` doc."""
    prefix = f"{key}."
    keys = site.get().things({"key~": f"{prefix}*", "limit": MAX_TRANSLATIONS})
    tags = (k[len(prefix) :] for k in keys)
    return sorted(tag for tag in tags if LANG_TAG_RE.match(tag))


# Translations are added by hand a few times a year, so an hour-stale list costs
# nothing and this keeps the extra lookup off the common path. memoize rather
# than memcache_memoize: the latter refreshes on a worker thread, where
# web.ctx.site is unset unless a prethread restores it.
get_translations = cache.memoize(engine="memcache", key="i18n_pages.translations", expires=dateutil.HOUR_SECS)(get_translations_uncached)


@public
def i18n_alternate_links(page_key: str) -> list[str]:
    """``<link rel="alternate" hreflang>`` tags for an i18n page's head.

    Empty unless the page has at least two translations: one translation is not
    a set, and hreflang describes the alternatives to the page you are on.
    """
    # get_i18n_page stores the home page's translations under /index.
    lookup_key = "/index" if page_key == "/" else page_key
    langs = get_translations(lookup_key)
    if len(langs) < 2:
        return []

    base = web.websafe(web.ctx.home + page_key)
    links = [f'<link rel="alternate" hreflang="{lang}" href="{base}?lang={lang}" />' for lang in langs]
    # The bare URL negotiates from Accept-Language and falls back to English, so
    # it is what a crawler with no language preference should be sent to.
    links.append(f'<link rel="alternate" hreflang="x-default" href="{base}" />')
    return links
