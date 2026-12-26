"""Render wiki page bodies (Markdown + ``{{Macro()}}`` calls) without web.py.

web.py renders ``/type/page`` bodies with Infogami's ``format()``, which looks
macros up in ``macro.macrostore`` — a Templetor-backed store of on-disk and
wiki-defined macros. FastAPI renders the same syntax through the small registry
below instead, so a page body can only reach the handful of macros listed here.

A page body is data written by anyone who can edit the page, so it is never
compiled as a template. ``{{Name(args)}}`` calls are found by Infogami's
Markdown pattern, and their arguments are checked by ``macro_eval``, which
accepts literals only. Jinja or Templetor syntax in a body comes out as text.
"""

from collections.abc import Callable
from typing import Any

import web

from infogami.utils import macro as infogami_macro
from openlibrary.core.jinja import render_jinja_template
from openlibrary.utils.request_context import site


def _list_pages(path: str, limit: int, offset: int) -> list:
    """Infogami's ``core.db.list_pages``, reading the request-scoped site.

    The Infogami original goes through the thread-local site, which FastAPI never
    populates.
    """
    query: dict[str, Any] = {}
    if path != "/":
        query["key~"] = f"{path}/*"
    query["a:type!="] = "/type/delete"
    query["b:type!="] = "/type/redirect"
    query["sort"] = "key"
    query["limit"] = limit
    query["offset"] = offset
    current_site = site.get()
    return [current_site.get(key, lazy=True) for key in current_site.things(query)]


def build_macro_registry(*, path: str = "", page: int = 0, homepath: str = "", q: str = "", lang: str | None = None) -> dict[str, Callable[..., str]]:
    """The macros a page body may call, bound to this request's values.

    Each entry takes the arguments the wiki macro of the same name takes, so a
    body written for web.py calls them unchanged. Request-dependent values are
    bound here rather than read inside a macro: read during rendering they can
    return another visitor's value (`docs/core/fastapi-pages.md`).
    """
    # The macros take a `path`/`q` of their own, so hold the request's values
    # under names their signatures can't shadow.
    request_path, request_q = path, q

    def QueryCarousel(
        query: str,
        title: str | None = None,
        sort: str = "new",
        key: str = "",
        limit: int = 20,
        search: bool = False,
        has_fulltext_only: bool = True,
        url: str | None = None,
        layout: str = "ol-carousel",
        user_lang_only: bool = False,
        fallback: bool = False,
        safe_mode: bool = True,
    ) -> str:
        # Imported here, not at registry-build time: importing partials pulls in
        # openlibrary.plugins.openlibrary.code, which calls setup() at import.
        from openlibrary.plugins.openlibrary.partials import query_carousel

        return query_carousel(
            query=query,
            title=title,
            sort=sort,
            key=key,
            limit=limit,
            search=search,
            has_fulltext_only=has_fulltext_only,
            url=url,
            layout=layout,
            user_lang_only=user_lang_only,
            fallback=fallback,
            safe_mode=safe_mode,
            lang=lang if user_lang_only else None,
        )

    def ListCarousel(
        list_key: str,
        title: str | None = None,
        sort: str = "new",
        key: str = "",
        limit: int = 20,
        has_fulltext_only: bool = True,
        url: str | None = None,
        layout: str = "ol-carousel",
        safe_mode: bool = True,
    ) -> str:
        return QueryCarousel(
            query=list_key,
            title=title,
            sort=sort,
            key=key,
            limit=limit,
            has_fulltext_only=has_fulltext_only,
            url=url,
            layout=layout,
            safe_mode=safe_mode,
        )

    def PageList(path: str = "", limit: int = 500) -> str:
        # web.py reads `path` from the query string, falling back to the macro
        # argument (macros/PageList.html); same precedence here.
        pages = _list_pages(request_path or path, limit=limit, offset=page * limit)
        return render_jinja_template("PageList.html.jinja", pages=pages, homepath=homepath)

    def SubjectSearch() -> str:
        return render_jinja_template("SubjectSearch.html.jinja", q=request_q)

    def iframe(url: str, **attrs: Any) -> str:
        return render_jinja_template("iframe.html.jinja", url=url, attrs=attrs)

    return {"QueryCarousel": QueryCarousel, "ListCarousel": ListCarousel, "PageList": PageList, "SubjectSearch": SubjectSearch, "iframe": iframe}


def call_macro(name: str, args: str, registry: dict[str, Callable[..., str]]) -> str:
    """Infogami's ``macro.call_macro`` against `registry` instead of the macrostore."""
    macro = registry.get(name)
    if macro is None:
        return "Unknown macro: <pre>%s</pre>" % name
    try:
        result = str(infogami_macro.macro_eval(macro, f"{name}({args})"))
    except Exception as e:  # noqa: BLE001 - parity with Infogami: one bad macro must not blank the page
        return f"{name} failed with error: <pre>{web.websafe(str(e))}</pre>"

    # `macro_eval` reports a bad call by echoing it back, and the call comes
    # from the page body. Macros are substituted after OLMarkdown has
    # sanitized the page, so an unescaped echo would reach the reader intact.
    # This escapes it; web.py does not, which is #14388's one deliberate
    # difference from `format()`.
    if result.startswith("ERROR: Invalid"):
        return web.websafe(result)
    return result


def render_wiki_body(text: str | None, **request_values: Any) -> str:
    """The HTML for a wiki page body, as web.py's ``format()`` produces it.

    `request_values` are the per-request values the macros need: `path`, `page`,
    `homepath`, `q` and `lang`. See `build_macro_registry`.
    """
    # Open Library's get_markdown, not Infogami's: in production the Infogami
    # name is monkey-patched to this one at startup, and it builds an
    # OLMarkdown (line breaks, autolinking, sanitized output) rather than a
    # bare Markdown. Calling it directly means rendering does not depend on
    # that patch having run.
    from openlibrary.plugins.upstream.utils import get_markdown

    md = get_markdown(text or "")
    html = md.convert()

    # Set on the Markdown instance by Infogami's MacroExtension.
    macros: dict[str, tuple[str, str]] = getattr(md, "macros", {})
    if not macros:
        return html

    registry = build_macro_registry(**request_values)
    for placeholder, (name, args) in macros.items():
        html = html.replace(f"<p>{placeholder}\n</p>", call_macro(name, args, registry))
    return html
