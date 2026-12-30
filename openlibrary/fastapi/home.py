"""`/`: the home page."""

from __future__ import annotations

import asyncio
import random

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import RedirectResponse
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
    get_random_borrowable_ebook_keys,
    get_shelf_marc,
)
from openlibrary.plugins.openlibrary.home_member import greeting_name
from openlibrary.plugins.upstream.utils import convert_iso_to_marc, get_populated_languages
from openlibrary.utils.request_context import get_preferred_lang, get_request_lang

pages = APIRouter(route_class=SitePageRoute)

OPEN_GRAPH = {
    "og:title": "OpenLibrary.org",
    "og:description": "Open Library is an open, editable library catalog, building towards a web page for every book ever published.",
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
    metatags = tuple(Markup('<meta property="{}" content="{}" />').format(name, content) for name, content in OPEN_GRAPH.items())
    return SitePage(body, page=PageMeta(title=_("Welcome to Open Library"), cssfile="home", metatags=metatags))


@pages.get("/random")
def random_book() -> RedirectResponse:
    """Send the reader to a random borrowable ebook in a populated language, or any language otherwise."""
    populated = get_populated_languages()
    user_lang = next(
        (marc for lang in (get_preferred_lang(), get_request_lang()) if (marc := convert_iso_to_marc(lang)) and marc in populated),
        None,
    )
    keys = get_random_borrowable_ebook_keys(1000, language=user_lang)
    if not keys and user_lang is not None:
        keys = get_random_borrowable_ebook_keys(1000, language=None)
    if not keys:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No borrowable ebooks found")
    return RedirectResponse(random.choice(keys), status_code=status.HTTP_303_SEE_OTHER)
