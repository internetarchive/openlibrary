"""Precomputed data for the site head (``templates/shell/head.html.jinja``).

The head is its own concern and pulls from a distinct set of per-page values,
so it is grouped separately from the rest of ``LayoutContext``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from openlibrary.core.shell._util import _safe
from openlibrary.i18n import PAGE_CATALOG_SOURCES

if TYPE_CHECKING:
    from openlibrary.core.shell.request import PageMeta, ShellRequest
    from openlibrary.core.shell.user import ShellUser


@dataclass(frozen=True)
class SentryContext:
    """Precomputed Sentry values for the site head, if Sentry is enabled."""

    traceparent: str
    baggage: str
    frontend_config_json: str

    @classmethod
    def build(cls) -> SentryContext | None:
        from openlibrary.plugins.upstream.utils import json_encode
        from openlibrary.utils.sentry import get_sentry

        sentry = _safe(get_sentry, None)
        if not sentry or not _safe(lambda: bool(sentry.enabled), False):
            return None
        return cls(
            traceparent=_safe(lambda: sentry.get_traceparent() or "", ""),
            baggage=_safe(lambda: sentry.get_baggage() or "", ""),
            frontend_config_json=_safe(lambda: json_encode(sentry.get_frontend_config()), "{}"),
        )


@dataclass(frozen=True)
class HeadContext:
    """Precomputed data for the site head (``shell/head.html.jinja``)."""

    title: str
    domain: str
    canonical_url: str
    disable_analytics: bool
    page_css_path: str
    experiments_json: str
    robots: str
    description: str
    links: list[str]
    metatags: list[str]
    icon_sprite_url: str
    # The Matomo "Days Since Registration" dimension, e.g. "visitor" or "d90+".
    days_registered: str
    sentry: SentryContext | None
    # The script with the page language's translations for ``i18n.js``; None in English.
    javascript_catalog_url: str | None

    @classmethod
    def build(cls, *, req: ShellRequest, page: PageMeta, user: ShellUser | None) -> HeadContext:
        from openlibrary.accounts import get_days_registered
        from openlibrary.plugins.upstream.utils import canonical_url, icon_sprite_url, json_encode
        from openlibrary.utils.request_context import get_request_lang

        return cls(
            title=page.title,
            domain=req.host,
            # The host comes from the client: a malformed one (``Host: [``) makes urlparse raise.
            canonical_url=_safe(lambda: canonical_url(req.host, req.readable_path, f"?{req.query_string}" if req.query_string else ""), ""),
            disable_analytics=page.disable_analytics,
            page_css_path=f"build/css/page-{page.cssfile}.css",
            experiments_json=_safe(lambda: json_encode(req.experiments), "{}"),
            robots=page.robots,
            description=page.description,
            links=list(page.links),
            metatags=list(page.metatags),
            icon_sprite_url=_safe(icon_sprite_url, "/static/icons/sprite.svg"),
            days_registered=_safe(lambda: get_days_registered(user), "visitor"),
            sentry=SentryContext.build(),
            javascript_catalog_url=_safe(lambda: javascript_catalog_url(get_request_lang()), None),
        )


def javascript_catalog_url(lang: str, page: str | None = None) -> str | None:
    """The URL of ``static/build/i18n/<lang>.js``, or of one page's ``<lang>.<page>.js``.

    ``make i18n`` writes them. None when there's no such file.
    """
    from openlibrary.plugins.upstream.code import static_url

    # The language comes from the client (``?lang=``), so it mustn't reach the filesystem as a path.
    if lang == "en" or not re.fullmatch(r"[a-z]{2,3}", lang):
        return None
    if page and page not in PAGE_CATALOG_SOURCES:
        return None
    try:
        return static_url(f"build/i18n/{lang}.{page}.js" if page else f"build/i18n/{lang}.js")
    except OSError:
        return None
