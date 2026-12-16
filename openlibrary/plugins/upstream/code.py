"""Upstream customizations."""

import functools
import hashlib
import json
import os.path
import random
import re
from dataclasses import dataclass
from typing import Any, Literal

import web
from markupsafe import escape

from infogami import config
from infogami.core import code as core
from infogami.infobase import client
from infogami.plugins.api.code import jsonapi, make_query
from infogami.plugins.api.code import request as infogami_request
from infogami.utils import delegate
from infogami.utils.context import context
from infogami.utils.view import (
    public,
    render,
    render_template,  # used for its side effects
    safeint,
)
from openlibrary import accounts  # noqa: F401 side effects may be needed
from openlibrary.book_providers import partner_names
from openlibrary.contribute import book_page
from openlibrary.contribute.field_guides import get_field_guides
from openlibrary.core import lending
from openlibrary.core.helpers import affiliate_id
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.source_records import SOURCE_NAMES
from openlibrary.plugins.upstream import (
    addbook,
    addtag,
    book_markup,
    borrow,  # noqa: F401 side effects may be needed
    checkins,
    covers,
    edits,
    lenny,  # noqa: F401 side effects may be needed
    likes,  # noqa: F401 side effects may be needed
    merge_authors,
    models,
    recentchanges,  # noqa: F401 side effects may be needed
    spamcheck,
    utils,
    yearly_reading_goals,
)  # TODO: unused imports?
from openlibrary.plugins.upstream.utils import (
    Request,
    add_metatag,
    get_identifier_config,
    has_unsafe_url_scheme,
    is_safe_redirect,
    render_component,
    vue_component_html,
)

if not config.get("coverstore_url"):
    config.coverstore_url = "https://covers.openlibrary.org"  # type: ignore[attr-defined]

import logging

from openlibrary.utils.request_context import get_print_disabled, site

logger = logging.getLogger("openlibrary.plugins.upstream.code")


class history(delegate.mode):
    """Overwrite ?m=history to remove IP"""

    encoding = "json"

    @jsonapi
    def GET(self, path):
        query = make_query(web.input(), required_keys=["author", "offset", "limit"])
        query["key"] = path
        query["sort"] = "-created"
        # Possibly use infogami.plugins.upstream.utils get_changes to avoid json load/dump?
        history = json.loads(infogami_request("/versions", data={"query": json.dumps(query)}))
        for _, row in enumerate(history):
            row.pop("ip")
        return json.dumps(history)


# The ?m=edit form fields that are rendered as links: website#0, wikipedia, links#0.url.
LINK_FIELD_RE = re.compile(r"(website|wikipedia)(#[^.]*)?|links#[^.]*\.url")


class edit(core.edit):
    """Overwrite ?m=edit behaviour for author, book, work, and people pages."""

    def GET(self, key):
        page = site.get().get(key)
        editable_keys_re = re.compile(r"/(authors|books|works|tags|lists|series|people/[^/]+/lists)/OL.*")
        if editable_keys_re.match(key):
            if page is None:
                return web.seeother(key)
            else:
                return addbook.safe_seeother(page.url(suffix="/edit"))
        else:
            return core.edit.GET(self, key)

    def POST(self, key):
        # A direct POST to ?m=edit saves any page, skipping the checks on the /edit forms.
        if any(LINK_FIELD_RE.fullmatch(k) and has_unsafe_url_scheme(v) for k, v in web.input(_method="post").items()):
            raise web.badrequest()
        # core.edit.POST redirects to this parameter after saving.
        if (redirect := web.input(_method="GET").get("redirect")) and not is_safe_redirect(redirect):
            raise web.badrequest()
        is_profile = re.match("/people/[^/]+", key)
        if spamcheck.is_spam(web.input(), allow_privileged_edits=not is_profile):
            return render_template("message.html", "Oops", "Something went wrong. Please try again later.")
        return core.edit.POST(self, key)


class view(core.view):
    """Prepare lending/availability in Python for /works and /books HTML views.

    Other types and modes/encodings continue through their existing handlers.
    """

    def GET(self, path):
        if path.startswith("/authors/"):
            i = web.input(page=None, q="", mode="", rows=None)
            page_num = safeint(i.page, 1)
            # The template honors ?rows= (default 20), so the last page must too
            rows = max(1, safeint(i.rows, 20))
            if page_num > 1 and (author := site.get().get(path)) and author.type.key == "/type/author":
                from openlibrary.plugins.worksearch.code import works_by_author

                num_found = works_by_author(
                    author.get_olid(),
                    rows=0,
                    query=i.q,
                    has_fulltext=i.mode == "ebooks",
                    facet=False,
                    request_label="AUTHOR_BOOKS_PAGE_COUNT",
                ).num_found
                # num_found is None when Solr errors; render the page as before rather than 500
                if num_found is not None and page_num > max(1, -(-num_found // rows)):
                    web.ctx.status = "404 Not Found"

        # Everything else goes through core.view unchanged, without the
        # redundant get_version() load below.
        if not path.startswith(("/works/", "/books/")):
            return core.view.GET(self, path)

        i = web.input(v=None, next=None)
        if i.v is not None and safeint(i.v, None) is None:
            raise web.seeother(web.changequery(v=None))

        p = core.db.get_version(path, i.v)
        if p is None or p.type.key not in ("/type/work", "/type/edition"):
            return core.view.GET(self, path)

        # ?next, with or without a value, is the only way in to the prototype book page.
        if i.next is not None and (next_page := render_book_page_next(p)):
            return next_page

        # context.user avoids a second, non-memoized get_user() round-trip.
        try:
            book_page_context = prepare_book_page(p, i, context.user)
        except Exception:
            logger.exception("prepare_book_page failed for %r; falling back to core.view", path)
            return core.view.GET(self, path)
        return render.viewpage(p, book_page_context)


# handlers for change photo and change cover


class change_cover(delegate.mode):
    path = r"(/books/OL\d+M)/cover"

    def GET(self, key):
        page = site.get().get(key)
        if page is None or page.type.key not in ["/type/edition", "/type/author"]:
            raise web.seeother(key)
        return render.change_cover(page)


class change_photo(change_cover):
    path = r"(/authors/OL\d+A)/photo"


del delegate.modes["change_cover"]  # delete change_cover mode added by openlibrary plugin


class components_test(delegate.page):
    path = "/_dev/components/HelloWorld"

    def GET(self):
        return render_component("HelloWorld") + render_component("HelloWorld")


class library_explorer(delegate.page):
    path = "/explore"

    def GET(self):
        # Local imports: this handler is temporary.
        from markupsafe import escape

        from openlibrary.core.jinja import render_jinja_template
        from openlibrary.i18n import gettext as _

        context.setdefault("bodyclass", []).extend(("full-width", "library-explorer"))
        body = render_jinja_template("library_explorer.html.jinja", vue_component_html=vue_component_html)
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("Library Explorer")))


class merge_work(delegate.page):
    path = "/works/merge"

    def GET(self):
        i = web.input(records="", mrid=None, primary=None)
        user = site.get().get_user()

        if user is None:
            raise web.unauthorized()
        has_access = user and user.is_librarian_or_higher()
        if not has_access:
            raise web.forbidden()

        optional_kwargs = {}
        if not user.is_super_librarian_or_higher():
            optional_kwargs["can_merge"] = "false"

        return render_template("merge/works", mrid=i.mrid, primary=i.primary, **optional_kwargs)


@functools.cache
@public
def static_url(path):
    """Takes path relative to static/ and constructs url to that resource with hash."""
    pardir = os.path.pardir
    fullpath = os.path.abspath(os.path.join(__file__, pardir, pardir, pardir, pardir, "static", path))
    with open(fullpath, "rb") as in_file:
        digest = hashlib.md5(in_file.read()).hexdigest()
    return f"/static/{path}?v={digest}"


@public
def get_document(key, limit_redirs=5):
    doc = None
    for i in range(limit_redirs):
        doc = site.get().get(key)
        if doc is None:
            return None
        if doc.type.key == "/type/redirect":
            key = doc.location
        else:
            return doc
    return doc


@dataclass
class BookPageContext:
    """Data needed to render a /works or /books page, prepared in Python
    before the template renders so that no lending/availability I/O
    (including the ground-truth availability fallback) happens from
    inside a template.
    """

    work: Any
    edition: Any
    editions: list
    editions_limit: int | None
    previews: list
    show_observations: bool
    lending_state: str
    # The empty fields this page offers the reader to fill in, each with its "Add" button's name. See contribute/book_page.py.
    fill_slots: dict[str, str]
    fill_url: str = book_page.URL


def _resolve_work(page):
    """Return the work for a /works or /books page, and whether to show
    reader observations (hidden for editions without a real work)."""
    if page.key.startswith("/works"):
        return page, True
    if page.works:
        return next(iter(page.works)), True
    return page.make_work_from_orphaned_edition(), False


def _resolve_edition_request(page, query_params):
    """Resolve the edition explicitly requested via `?edition=key:`, the
    edition itself on /books pages, or a provider/id pair for `provider:id`.

    Returns (requested_edition, provider, selected_id); requested_edition is
    None when the caller should fall back to picking the best edition.
    """
    if query_params.get("edition", "").startswith("key:"):
        return core.db.get_type(query_params.get("edition").split(":")[1]), None, None
    if page.key.startswith("/books"):
        # We are on an editions page: an edition has been explicitly selected
        return page, None, None
    if query_params.get("edition"):
        from openlibrary.book_providers import get_book_provider_by_name

        if ":" in query_params.get("edition"):
            provider_name, selected_id = query_params.get("edition").split(":", 1)
        else:
            provider_name, selected_id = "ia", query_params.get("edition")
        return None, get_book_provider_by_name(provider_name), selected_id
    return None, None, None


def _fetch_editions(work, requested, provider, selected_id, mode):
    """Fetch a work's editions, applying the ebooks-only / edition-limit rules.

    Book availability of the fetched editions is injected by the bulk
    get_availability API inside get_sorted_editions().
    """
    edition_count = work.edition_count if work and work.edition_count else 1
    ebooks_only = (mode == "ebooks") or (mode != "all" and edition_count > 10)

    # For performance reasons, limit to 10 ebooks.
    # Tradeoff: limits our ability to select best edition.
    editions_limit = None if mode in ("all", "ebooks") else 10
    # keys ensures the current edition we're on or requested edition are fetched by get_sorted_editions
    if requested:
        keys = [requested.key]
    elif provider:
        # provider is only ever set alongside selected_id, above.
        assert selected_id is not None
        keys = provider.get_olids(selected_id)
    else:
        keys = None

    editions = []
    if ebooks_only:
        editions = work.get_sorted_editions(ebooks_only=ebooks_only, limit=editions_limit, keys=keys)
    if not editions:
        editions = work.get_sorted_editions(limit=editions_limit, keys=keys)
    return editions, editions_limit


def _select_edition(editions, requested, provider, selected_id, page):
    """Pick the edition to render: the explicitly requested one, the one
    matching a requested provider/id, else the default best edition."""
    if not editions:
        return requested or page, provider
    if requested:
        return requested, provider
    if provider:
        return next((e for e in editions if selected_id in provider.get_identifiers(e)), editions[0]), provider
    from openlibrary.book_providers import get_best_edition

    return get_best_edition(editions)


def _attach_availability(edition, availabilities):
    """Seed the selected edition's availability from the bulk map, falling
    back to the ground-truth API for that edition only when bulk errored
    (the one outbound call left on book pages)."""
    if not edition.get("availability"):
        edition["availability"] = (edition.get("ocaid") and availabilities.get(edition["ocaid"])) or {}

    ocaid = edition.get("ocaid")
    if edition.get("availability", {}).get("status") == "error" and ocaid:
        try:
            if gt := lending.get_cached_groundtruth_availability(ocaid):
                # Copy, not mutate: the bulk dict may be shared with availabilities/editions
                edition["availability"] = {**edition["availability"], **gt}
        except Exception:
            # Unlike the old template-side call (caught by Templetor's
            # saferender()), an uncaught exception here would 500 the whole
            # page. Keep the bulk ("error") availability instead.
            logger.exception("get_cached_groundtruth_availability(%r) failed; keeping bulk availability", ocaid)


def catalog_labels() -> dict[str, dict]:
    """Names and link templates for a record's identifiers, classifications and sources, for rendering them client-side."""

    def identifiers(kind: Literal["work", "edition"]) -> dict[str, dict]:
        return {i.name: {"label": i.get("label") or i.name, "url": i.get("url") or ""} for i in get_identifier_config(kind).identifiers}

    edition = identifiers("edition")
    if amazon := edition.get("amazon"):
        amazon["url"] += f"?tag={affiliate_id('amazon')}"
    return {
        "edition": edition,
        "work": identifiers("work"),
        "classifications": {c.name: c.get("label") or c.name for c in get_identifier_config("edition").classifications},
        "sources": SOURCE_NAMES,
        "partners": partner_names(),
    }


def render_book_page_next(page) -> web.template.TemplateResult | None:
    """The prototype book page for a work or edition, or None for an edition that has no work.

    The component loads the book's data itself, so only what search engines and link previews read is looked up here.
    """
    if page.type.key == "/type/work":
        work, edition = page, None
    elif page.works:
        work, edition = page.works[0], page
    else:
        return None

    markup = book_markup.build(work, edition, Request().canonical_url)
    for name, content in markup.open_graph.items():
        add_metatag(property=name, content=content)
    context["description"] = markup.description
    context["robots"] = "noindex,nofollow"
    context["cssfile"] = "book-next"
    context.setdefault("bodyclass", []).append("full-width")
    attrs = {
        "work-key": work.key,
        "edition-key": edition.key if edition else "",
        "lang": web.ctx.get("lang") or "en",
        # Signed in as well, as lending.get_lending_state requires.
        "print-disabled": "1" if get_print_disabled() and context.get("user") else "",
        # Shows one of the bundled demo books in place of this one.
        "demo": web.input(demo="").demo,
        "catalog-labels": catalog_labels(),
    }
    body = render_jinja_template(
        "books/book_page_next.html.jinja",
        vue_component_html=vue_component_html,
        attrs=attrs,
        fill_url=book_page.URL,
        structured_data=markup.structured_data,
    )
    # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
    return web.template.TemplateResult(__body__=body, title=escape(markup.title))


def prepare_book_page(page, query_params, user=None) -> BookPageContext:
    """Resolves the work, selected edition, and lending state for a /works
    or /books page. Ported from type/edition/view.html so that no
    lending/availability I/O (including the ground-truth fallback) happens
    from inside a template.

    :param page: the Work or Edition already loaded for this request.
    :param query_params: a mapping supporting `.get(name, default)`, e.g. `web.input()`.
    :param user: the logged-in user, if any (only used to gate loan/waitlist checks).
    """
    work, show_observations = _resolve_work(page)

    # This can happen when looking at past versions of an edition whose
    # work has since been merged.
    if work.type.key == "/type/redirect":
        redir = work
        if (fetched := get_document(redir.key)) is not None:
            work = fetched
        else:
            logger.warning("get_document(%r) returned None for redirect %r", redir.key, page.key)
        work["title"] = "↪ " + redir.key

    requested, provider, selected_id = _resolve_edition_request(page, query_params)
    editions, editions_limit = _fetch_editions(work, requested, provider, selected_id, query_params.get("mode"))
    availabilities = {e.availability.get("identifier"): e.availability for e in editions}

    previews = [e for e in editions if e.get("ocaid")]

    edition, provider = _select_edition(editions, requested, provider, selected_id, page)
    _attach_availability(edition, availabilities)

    lending_state = lending.get_lending_state(
        edition or work,
        user=user,
        check_loan_status=bool(user),
    )

    return BookPageContext(
        work=work,
        edition=edition,
        editions=editions,
        editions_limit=editions_limit,
        previews=previews,
        show_observations=show_observations,
        lending_state=lending_state,
        fill_slots=_fill_slots(page, edition, query_params, user),
    )


def _fill_slots(page, edition, query_params, user) -> dict[str, str]:
    """The fields a signed-in reader is asked to fill in, on an edition's own page at its latest revision.

    A work page shows an edition the reader didn't choose, and an answer from their own copy would be wrong on it.
    """
    if not user or page.type.key != "/type/edition" or not edition or edition.key != page.key or page.is_fake_record() or query_params.get("v"):
        return {}
    field_guides = get_field_guides()
    return {fld: field_guides[fld].action for fld in book_page.open_fields(edition, site.get(), user.key)}


class revert(delegate.mode):
    def GET(self, key):
        raise web.seeother(web.changequery(m=None))

    def POST(self, key):
        i = web.input("v", _comment=None)
        v = i.v and safeint(i.v, None)

        if v is None:
            raise web.seeother(web.changequery({}))

        user = site.get().get_user()
        if not site.get().can_write(key) or not (user and user.is_super_librarian_or_higher()):
            return render.permission_denied(web.ctx.fullpath, "Permission denied to edit " + key + ".")

        thing = site.get().get(key, i.v)

        if not thing:
            raise web.notfound()

        def revert(thing):
            if thing.type.key == "/type/delete" and thing.revision > 1:
                prev = site.get().get(thing.key, thing.revision - 1)
                if prev.type.key in ["/type/delete", "/type/redirect"]:
                    return revert(prev)
                else:
                    prev._save("revert to revision %d" % prev.revision, action="revert-version")
                    return prev
            elif thing.type.key == "/type/redirect":
                redirect = site.get().get(thing.location)
                if redirect and redirect.type.key not in [
                    "/type/delete",
                    "/type/redirect",
                ]:
                    return redirect
                else:
                    # bad redirect. Try the previous revision
                    prev = site.get().get(thing.key, thing.revision - 1)
                    return revert(prev)
            else:
                return thing

        def process(value):
            if isinstance(value, list):
                return [process(v) for v in value]
            elif isinstance(value, client.Thing):
                if value.key:
                    if value.type.key in ["/type/delete", "/type/revert"]:
                        return revert(value)
                    else:
                        return value
                else:
                    for k in value:
                        value[k] = process(value[k])
                    return value
            else:
                return value

        for k in thing:
            thing[k] = process(thing[k])

        comment = i._comment or "reverted to revision %d" % v
        thing._save(comment, action="revert-version")
        raise web.seeother(key)


def setup():
    """Setup for upstream plugin"""
    models.setup()
    utils.setup()
    addbook.setup()
    addtag.setup()
    covers.setup()
    merge_authors.setup()
    # merge_works.setup() # ILE code
    edits.setup()
    checkins.setup()
    yearly_reading_goals.setup()

    from openlibrary.plugins.upstream import data, jsdef

    data.setup()

    # setup template globals
    from openlibrary.i18n import ugettext, ungettext

    web.template.Template.globals.update(
        {
            "_": ugettext,
            "ungettext": ungettext,
            "random": random.Random(),
            "commify": web.commify,
            "group": web.group,
            "storage": web.storage,
            "all": all,
            "any": any,
            "locals": locals,
        }
    )

    web.template.STATEMENT_NODES["jsdef"] = jsdef.JSDefNode


setup()
