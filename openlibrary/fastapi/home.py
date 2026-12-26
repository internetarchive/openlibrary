"""`/`: the home page."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter
from markupsafe import Markup

from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.home import (
    get_blog_posts,
    get_featured_tile_covers,
    get_genre_tiles,
    get_library_counts,
    get_library_stats,
    get_shelf_marc,
)
from openlibrary.plugins.openlibrary.home_member import greeting_name

pages = APIRouter(route_class=SitePageRoute)


def open_graph() -> dict[str, str]:
    return {
        "og:title": "OpenLibrary.org",
        "og:description": _("Open Library is an open, editable library catalog, building towards a web page for every book ever published."),
        "og:image": "https://openlibrary.org/static/images/ol-banner.png",
        "og:url": "https://openlibrary.org",
        "og:site_name": "Open Library",
    }


@pages.get("/")
async def home_page(user: CurrentUserDep) -> SitePage:
    featured_covers, library_counts, blog_posts, marc = await asyncio.gather(get_featured_tile_covers(), get_library_counts(), get_blog_posts(), get_shelf_marc())
    body = render_jinja_template(
        "home/index.html.jinja",
        reader_name=greeting_name(user),
        genres=get_genre_tiles(featured_covers, marc),
        stats=get_library_stats(library_counts),
        blog_posts=blog_posts or [],
    )
    metatags = tuple(Markup('<meta property="{}" content="{}" />').format(name, content) for name, content in open_graph().items())
    return SitePage(body, page=PageMeta(title=_("Welcome to Open Library"), cssfile="home", metatags=metatags))
