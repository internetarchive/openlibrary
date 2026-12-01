import json
import logging
import re
import urllib.parse
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal, cast

import web
from web.template import TemplateResult

from infogami import config  # noqa: F401 side effects may be needed
from infogami.utils import delegate
from infogami.utils.view import public, render
from openlibrary import accounts
from openlibrary.accounts.model import (
    OpenLibraryAccount,
    get_internet_archive_id,
)
from openlibrary.core.booknotes import Booknotes
from openlibrary.core.bookshelves import Bookshelves, ReadingLogSort
from openlibrary.core.bookshelves_events import BookshelvesEvents
from openlibrary.core.cache import memcache_memoize
from openlibrary.core.follows import PubSub
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.lending import add_availability, get_loan_history_data, get_loans_of_user
from openlibrary.core.models import LoggedBooksData, User
from openlibrary.core.observations import Observations, convert_observation_ids
from openlibrary.core.reading_state import ReadingState, get_reading_state, get_reading_state_sync
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import is_safe_redirect
from openlibrary.plugins.upstream.yearly_reading_goals import get_reading_goals
from openlibrary.plugins.worksearch.schemes.works import get_fulltext_min
from openlibrary.utils import dateutil, extract_numeric_id_from_olid
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.dateutil import current_year
from openlibrary.utils.request_context import caching_prethread, site

if TYPE_CHECKING:
    from web.template import TemplateResult

    from openlibrary.core.lists.model import List
    from openlibrary.core.shell.user import ShellUser
    from openlibrary.plugins.upstream.models import Work

logger = logging.getLogger("openlibrary.mybooks")

RESULTS_PER_PAGE: Final = 25

READING_LOG_SORTS: MappingProxyType[str, ReadingLogSort] = MappingProxyType(
    {
        "desc": "created desc",
        "asc": "created asc",
        "title": "title",
        "old": "old",
        "rating": "rating",
        "want_to_read": "want_to_read",
    }
)


class avatar(delegate.page):
    path = "/people/([^/]+)/avatar"

    def GET(self, username: str):
        url = User.get_avatar_url(username)
        raise web.seeother(url)


class mybooks_home(delegate.page):
    path = "/people/([^/]+)/books"

    def GET(self, username: str) -> TemplateResult:
        """Renders the template for the my books overview page

        The other way to get to this page is /account/books which is
        defined in /plugins/account.py account_my_books. But we don't
        need to update that redirect because it already just redirects
        here.
        """
        mb = MyBooksTemplate(username, key="mybooks")
        template = self.render_template(mb)
        return mb.render(header_title=_("Books"), template=template)

    def render_template(self, mb: MyBooksTemplate) -> TemplateResult:
        # Marshal loans into homogeneous data that carousel can render

        docs: dict[str, Any] = {"loans": [], "want-to-read": [], "currently-reading": [], "already-read": [], "stopped-reading": []}

        if mb.me:
            myloans = get_loans_of_user(mb.me.key)

            # Dictionary mapping dedup_key -> (book, timestamp, is_active)
            merged_books: dict[str, tuple[Any, float, bool]] = {}

            # Resolve books independently of loans: batch-fetch the unique loan
            # book keys, then keep fetching /type/redirect targets in batches
            # (up to 5 hops). Nothing is fetched inside the loan loop below.
            book_keys = list(dict.fromkeys(loan["book"] for loan in myloans if loan.get("book")))
            fetched_keys = set(book_keys)
            book_map: dict[str, Any] = {}
            if book_keys:
                book_map.update({b.key: b for b in site.get().get_many(book_keys)})

            for _ in range(5):
                redirect_locations = {
                    book.location
                    for book in book_map.values()
                    if getattr(getattr(book, "type", None), "key", None) == "/type/redirect" and book.location not in fetched_keys
                }
                if not redirect_locations:
                    break
                fetched_keys.update(redirect_locations)
                book_map.update({b.key: b for b in site.get().get_many(list(redirect_locations))})

            # Process loans in one loop, following redirect chains through book_map.
            for loan in myloans:
                book_key = loan.get("book")
                if not book_key:
                    continue
                book = book_map.get(book_key)
                if not book:
                    continue
                for _ in range(5):
                    if book and getattr(getattr(book, "type", None), "key", None) == "/type/redirect":
                        book = book_map.get(book.location)
                    else:
                        break
                if book:
                    book.loan = loan
                    works = getattr(book, "works", None)
                    work_key = works[0].key if works and len(works) > 0 else book.key
                    loaned_at = loan.get("loaned_at") or 0.0
                    merged_books[work_key] = (book, float(loaned_at), True)

            # Ownership gate, not just "is logged in": mb.username comes from the
            # URL, while mb.me is the session. get_loan_history_data() resolves S3
            # credentials for whichever username it is handed, so this must run
            # only on the patron's own page. The carousel is already rendered for
            # owners only, but that guard lives in the template -- keep the fetch
            # itself gated too rather than relying on the view layer.
            history_books = []
            if mb.is_my_page:
                try:
                    history_data = get_loan_history_data(mb.username, page=1, s3_cookie=web.cookies().get("s3"))
                    history_books = [doc for doc in history_data.get("docs", []) if not doc.get("ia_only")]
                except Exception:
                    # Deliberately non-fatal: My Books must still render its
                    # active loans and every other shelf if IA is unreachable.
                    # But log it -- swallowing this silently makes a missing
                    # history section indistinguishable from an empty one, with
                    # nothing in the logs to tell them apart.
                    logger.exception("Failed to fetch loan history for %s; rendering without it", mb.username)

            for book in history_books:
                works = getattr(book, "works", None)
                work_key = works[0].key if works and len(works) > 0 else book.key
                updatedate = book.get("last_loan_date") or ""
                try:
                    timestamp = datetime.fromisoformat(updatedate.replace(" ", "T")).timestamp()
                except ValueError:
                    timestamp = 0.0

                # Add history record only if no active loan exists for this book
                if work_key not in merged_books:
                    merged_books[work_key] = (book, timestamp, False)

            # Sort: active loans first (is_active=True > False), then by timestamp desc.
            # This ensures a currently-borrowed book always ranks above a recently-returned one.
            total_results = len(merged_books)
            sorted_entries = sorted(merged_books.values(), key=lambda x: (x[2], x[1]), reverse=True)
            final_books = [entry[0] for entry in sorted_entries[:18]]

            docs["loans"] = web.Storage({"docs": final_books, "total_results": total_results})

        if mb.me or mb.is_public:
            want_to_read = mb.readlog.get_works("want-to-read", limit=6)
            currently_reading = mb.readlog.get_works("currently-reading", limit=6)
            already_read = mb.readlog.get_works("already-read", limit=6)
            stopped_reading = mb.readlog.get_works("stopped-reading", limit=6)
            works = want_to_read.docs + currently_reading.docs + already_read.docs + stopped_reading.docs

            def get_edition(solr_doc: web.Storage | dict) -> dict | None:
                editions_raw = cast(dict | list[dict], solr_doc.get("editions"))
                if isinstance(editions_raw, dict):
                    editions = editions_raw.get("docs", [])
                else:
                    editions = editions_raw or []

                return editions[0] if editions else None

            add_availability([get_edition(doc) or doc for doc in works if doc.get("title")])

            docs |= {"want-to-read": want_to_read, "currently-reading": currently_reading, "already-read": already_read, "stopped-reading": stopped_reading}

        return render["account/mybooks"](
            mb.user,
            docs,
            key=mb.key,
            public=mb.is_public,
            owners_page=mb.is_my_page,
            counts=mb.counts,
            lists=mb.lists,
            component_times=mb.component_times,
            current_goal=mb.current_goal,
        )


class mybooks_notes(delegate.page):
    path = "/people/([^/]+)/books/notes"

    def GET(self, username):
        i = web.input(page=1)
        mb = MyBooksTemplate(username, key="notes")
        if mb.is_my_page:
            docs = PatronBooknotes(mb.user).get_notes(page=int(i.page))
            template = render["account/notes"](docs, mb.user, mb.counts["notes"], page=int(i.page))
            return mb.render(header_title=_("Notes"), template=template)
        raise web.seeother(mb.user.key)


class mybooks_reviews(delegate.page):
    path = "/people/([^/]+)/books/observations"

    def GET(self, username):
        i = web.input(page=1)
        mb = MyBooksTemplate(username, key="observations")
        if mb.is_my_page:
            docs = PatronBooknotes(mb.user).get_observations(page=int(i.page))
            template = render["account/observations"](docs, mb.user, mb.counts["observations"], page=int(i.page))
            return mb.render(header_title=_("Reviews"), template=template)
        raise web.seeother(mb.user.key)


class mybooks_feed(delegate.page):
    path = "/people/([^/]+)/books/feed"

    def GET(self, username):
        mb = MyBooksTemplate(username, key="feed")
        if mb.is_my_page:
            docs = PubSub.get_feed_sync(username)
            doc_count = len(docs)
            meta_photo_url = "https://archive.org/services/img/%s" % get_internet_archive_id(mb.me.key)
            template = render["account/reading_log"](
                docs,
                mb.key,
                doc_count,
                doc_count,
                mb.is_my_page,
                current_page=1,
                user=mb.me,
                meta_photo_url=meta_photo_url,
            )
            return mb.render(header_title=_("My Feed"), template=template)
        raise web.seeother(mb.user.key)


class readinglog_stats(delegate.page):
    path = "/people/([^/]+)/books/(want-to-read|currently-reading|already-read|stopped-reading)(/year/\\d{4})?/stats"

    def GET(self, username, key="want-to-read", year=None):
        user = site.get().get("/people/%s" % username)
        if not user:
            return render.notfound("User %s" % username, create=False)

        cur_user = accounts.get_current_user()
        if not cur_user or cur_user.key.split("/")[-1] != username:
            return render.permission_denied(web.ctx.path, "Permission Denied")

        yearly_reads = BookshelvesEvents.get_user_yearly_read_counts(username)
        if year:
            # eg '/year/2025'; skip the '/year/'
            year = int(year.split("/")[-1])

        readlog = ReadingLog(user=user)
        works = readlog.get_works(key, page=1, limit=2000, year=year).docs
        works_json = [
            {
                # Fallback to key if it is a redirect
                "title": w.get("title") or w.key,
                "subtitle": w.get("subtitle"),
                "key": w.get("key"),
                "author_keys": ["/authors/" + key for key in w.get("author_key", [])],
                "first_publish_year": w.get("first_publish_year") or None,
                "subjects": w.get("subject"),
                "subject_people": w.get("person"),
                "subject_places": w.get("place"),
                "subject_times": w.get("time"),
            }
            for w in works
        ]
        author_keys = {a for work in works_json for a in work["author_keys"]}
        authors_json = [
            {
                "key": a.key,
                "name": a.name,
                "birth_date": a.get("birth_date"),
            }
            for a in site.get().get_many(list(author_keys))
        ]
        return render["account/readinglog_stats"](
            works_json,
            authors_json,
            len(works_json),
            user.key,
            user.displayname,
            web.ctx.path.rsplit("/", 1)[0],
            key,
            lang=web.ctx.lang,
            year=year,
            yearly_reads=yearly_reads,
        )


class readinglog_yearly(delegate.page):
    path = "/people/([^/]+)/books/already-read/year/([0-9]+)"

    def GET(self, username, year=None):
        year = int(year or current_year())
        if year < 1000:
            # The year is used in a LIKE statement when we query for the yearly summary, so
            # ensuring that the year is at least four digits long avoids incorrect results.
            raise web.badrequest(message="Year must be four digits")
        mb = MyBooksTemplate(username, "already-read")
        mb.selected_year = str(year)
        template = mybooks_readinglog().render_template(mb, year=year)
        return mb.render(template=template, header_title=_("Already Read"))


class mybooks_readinglog(delegate.page):
    path = r"/people/([^/]+)/books/(want-to-read|currently-reading|already-read|stopped-reading)"

    def GET(self, username, key="want-to-read"):
        mb = MyBooksTemplate(username, key)
        if mb.is_my_page or mb.is_public:
            # NOTE: Page title for the "Currently Reading" shelf page.
            # NOTE: Example: "Currently Reading (42)". %(count)d is the number of books on this shelf.
            KEYS_TITLES = {
                "currently-reading": _(
                    "Currently Reading (%(count)d)",
                    count=mb.counts["currently-reading"],
                ),
                # NOTE: Page title for the "Want to Read" shelf page.
                # NOTE: Example: "Want to Read (17)". %(count)d is the number of books on this shelf.
                "want-to-read": _("Want to Read (%(count)d)", count=mb.counts["want-to-read"]),
                # NOTE: Page title for the "Already Read" shelf page.
                # NOTE: Example: "Already Read (203)". %(count)d is the number of books on this shelf.
                "already-read": _("Already Read (%(count)d)", count=mb.counts["already-read"]),
                # NOTE: Page title for the "Stopped Reading" shelf page.
                # NOTE: Example: "Stopped Reading (8)". %(count)d is the number of books on this shelf.
                "stopped-reading": _("Stopped Reading (%(count)d)", count=mb.counts["stopped-reading"]),
            }
            template = self.render_template(mb)
            return mb.render(header_title=KEYS_TITLES[key], template=template)
        raise web.seeother(mb.user.key)

    def render_template(self, mb: MyBooksTemplate, year: int | None = None):
        i = web.input(
            page=1,
            sort="desc",
            q="",
            results_per_page=RESULTS_PER_PAGE,
            mode="everything",
        )
        # Limit reading log filtering to queries of 3+ characters
        # because filtering the reading log can be computationally expensive.
        if len(i.q) < 3:
            i.q = ""

        # Construct fq parameter for ebooks filtering
        fq = None
        if i.mode == "ebooks":
            fq = [f"ebook_access:[{get_fulltext_min()} TO *]"]

        unavailable_sorts = [] if mb.is_my_page else ["rating"]
        if mb.counts.get(mb.key, 0) > Bookshelves.MAX_SOLR_ORDERED_SHELF_SIZE:
            unavailable_sorts += list(Bookshelves.SOLR_SORT_FIELDS)
        sort_order = "desc" if i.sort in unavailable_sorts else i.sort

        logged_book_data: LoggedBooksData = mb.readlog.get_works(
            key=mb.key,  # type: ignore
            page=i.page,
            sort="created",
            sort_order=sort_order,
            q=i.q,
            year=year,
            fq=fq,
        )
        if logged_book_data.sort is None:
            sort_order = None
        elif logged_book_data.sort != READING_LOG_SORTS.get(sort_order):
            sort_order = "desc"
        docs = add_availability(logged_book_data.docs, mode="openlibrary_work")
        doc_count = logged_book_data.total_results

        # Add ratings to "already-read" items.
        if include_ratings := mb.key == "already-read" and mb.is_my_page:
            logged_book_data.load_ratings()

        # Add yearly reading goals to the MyBooksTemplate
        if mb.key == "already-read" and mb.is_my_page:
            mb.yearly_reads = BookshelvesEvents.get_user_yearly_read_counts(mb.username)

        ratings = logged_book_data.ratings
        meta_photo_url = "https://archive.org/services/img/%s" % get_internet_archive_id(mb.user.key)
        return render["account/reading_log"](
            docs,
            mb.key,
            mb.counts[mb.key],
            doc_count,
            mb.is_my_page,
            i.page,
            sort_order=sort_order,
            unavailable_sorts=unavailable_sorts,
            user=mb.user,
            include_ratings=include_ratings,
            q=i.q,
            mode=i.mode,
            results_per_page=i.results_per_page,
            ratings=ratings,
            checkin_year=year,
            meta_photo_url=meta_photo_url,
        )


class mybooks_owned(delegate.page):
    path = r"/people/([^/]+)/books/books-i-own"

    def GET(self, username):
        mb = MyBooksTemplate(username, "books-i-own")
        # Ownership is private (#7293): only the owner may see their Books I Own.
        if not mb.is_my_page:
            raise web.seeother(mb.user.key)
        template = self.render_template(mb)
        # NOTE: Page title for the "Books I Own" shelf page.
        # NOTE: Example: "Books I Own (12)". %(count)d is the number of books owned.
        header_title = _("Books I Own (%(count)d)", count=mb.counts.get("books-i-own", 0))
        return mb.render(header_title=header_title, template=template)

    def render_template(self, mb: MyBooksTemplate):
        i = web.input(page=1, sort="desc", q="", results_per_page=RESULTS_PER_PAGE, mode="everything")
        if len(i.q) < 3:
            i.q = ""
        fq = [f"ebook_access:[{get_fulltext_min()} TO *]"] if i.mode == "ebooks" else None

        logged_book_data: LoggedBooksData = mb.readlog.get_owned_works(
            page=i.page,
            sort_order=i.sort,
            q=i.q,
            fq=fq,
        )
        docs = add_availability(logged_book_data.docs, mode="openlibrary_work")
        doc_count = logged_book_data.total_results
        meta_photo_url = "https://archive.org/services/img/%s" % get_internet_archive_id(mb.user.key)
        return render["account/reading_log"](
            docs,
            mb.key,
            mb.counts.get("books-i-own", 0),
            doc_count,
            mb.is_my_page,
            i.page,
            sort_order=i.sort,
            user=mb.user,
            include_ratings=False,
            q=i.q,
            mode=i.mode,
            results_per_page=i.results_per_page,
            ratings=[],
            checkin_year=None,
            meta_photo_url=meta_photo_url,
        )


@public
class MyBooksTemplate:
    # Reading log shelves
    READING_LOG_KEYS = frozenset(
        {
            "currently-reading",
            "want-to-read",
            "already-read",
            "stopped-reading",
        }
    )

    # Keys that can be accessed when not logged in
    PUBLIC_KEYS = READING_LOG_KEYS | {"lists", "list"} | {"mybooks"}

    # Keys that are only accessible when logged in
    # unioned with the public keys
    ALL_KEYS = PUBLIC_KEYS | {
        "loans",
        "feed",
        "waitlist",
        "notes",
        "observations",
        "imports",
        # "Books I Own" (#7293) is private: owner-only, not in PUBLIC_KEYS.
        "books-i-own",
    }

    def __init__(self, username: str, key: str) -> None:
        """The following is data required by every My Books sub-template (e.g. sidebar)"""
        self.username = username
        self.user = site.get().get("/people/%s" % self.username)

        if not self.user:
            raise web.notfound("User %s" % self.username)

        self.is_public = self.user.preferences().get("public_readlog", "no") == "yes"
        self.user_itemname = self.user.get_account().get("internetarchive_itemname")

        self.me = accounts.get_current_user()
        self.is_my_page = self.me and self.me.key.split("/")[-1] == self.username
        self.is_subscribed = self.me.is_subscribed_user(self.username) if self.me and self.is_public else -1
        self.key = key.lower()

        self.readlog = ReadingLog(user=self.user)
        self.lists = self.readlog.lists
        self.counts = self.readlog.reading_log_counts if (self.is_my_page or self.is_public) else {}

        self.yearly_reads: list[tuple[int, int]] = []
        self.selected_year = None

        if (self.me and self.is_my_page) or self.is_public:
            self.counts["followers"] = PubSub.count_followers_sync(self.username)
            self.counts["following"] = PubSub.count_following_sync(self.username)

        if self.me and self.is_my_page:
            self.counts.update(PatronBooknotes.get_counts(self.username))
            # Books I Own is private (#7293): only counted for the owner.
            self.counts["books-i-own"] = Bookshelves.count_owned_by_user_sync(self.username)

        self.component_times: dict = {}

        # Precompute reading goal once so both mybooks.html (mobile) and sidebar.html (desktop)
        # can render without blocking I/O in templates; avoids duplicate DB queries per request.
        self.current_goal = get_reading_goals(year=current_year()) if self.is_my_page else None

    def render_sidebar(self) -> TemplateResult:
        return render["account/sidebar"](
            self.username,
            self.key,
            self.is_my_page,
            self.is_public,
            self.counts,
            self.lists,
            self.component_times,
            self.current_goal,
        )

    def render(self, template: TemplateResult, header_title: str, page: List | None = None) -> TemplateResult:
        """
        Gather the data necessary to render the My Books template, and then
        render the template.
        """
        return render["account/view"](mb=self, template=template, header_title=header_title, page=page)

    def get_pending_action_banner(self) -> str:
        cookie = web.cookies().get("pending_action")
        if not cookie or cookie == "1":
            return ""

        try:
            data = json.loads(urllib.parse.unquote(cookie))
            if not isinstance(data, dict):
                return ""

            action = data.get("action")
            name = data.get("name", "")
            url = data.get("url")

            if not action or not url:
                return ""

            action_translated = _(action)

            msg_template = _("Continue %(link_start)s%(action)s%(link_mid)s%(name)s%(link_end)s")

            safe_url = web.net.websafe(url if is_safe_redirect(url) else "/")
            safe_action = web.net.websafe(action)

            msg = msg_template % {
                "link_start": f'<a href="{safe_url}" class="pending-action-link" data-action="{safe_action}"><strong>',
                "link_mid": "</strong> <em>" if name else "</strong>",
                "name": web.net.websafe(name) if name else "",
                "link_end": "</em></a>" if name else "</a>",
                "action": web.net.websafe(action_translated),
            }
            return msg

        except json.JSONDecodeError:
            return ""


class ReadingLog:
    """Manages the user's account page books (reading log, waitlists, loans)"""

    # Constants
    PRESET_SHELVES = Literal["Want to Read", "Already Read", "Currently Reading", "Stopped Reading"]
    READING_LOG_KEYS = Literal["want-to-read", "already-read", "currently-reading", "stopped-reading"]
    READING_LOG_KEY_TO_SHELF: MappingProxyType[READING_LOG_KEYS, PRESET_SHELVES] = MappingProxyType(
        {
            "want-to-read": "Want to Read",
            "already-read": "Already Read",
            "currently-reading": "Currently Reading",
            "stopped-reading": "Stopped Reading",
        }
    )

    def __init__(self, user=None):
        self.user = user or accounts.get_current_user()

    @property
    def lists(self) -> list:
        return self.user.get_lists(limit=1000)

    @property
    def booknotes_counts(self):
        return PatronBooknotes.get_counts(self.user.get_username())

    @property
    def get_sidebar_counts(self):
        counts = self.reading_log_counts
        counts.update(self.booknotes_counts)
        return counts

    @property
    def reading_log_counts(self) -> dict[str, int]:
        counts = Bookshelves.count_total_books_logged_by_user_per_shelf_sync(self.user.get_username()) if self.user.get_username() else {}
        return {
            "want-to-read": counts.get(Bookshelves.PRESET_BOOKSHELVES["Want to Read"], 0),
            "currently-reading": counts.get(Bookshelves.PRESET_BOOKSHELVES["Currently Reading"], 0),
            "already-read": counts.get(Bookshelves.PRESET_BOOKSHELVES["Already Read"], 0),
            "stopped-reading": counts.get(Bookshelves.PRESET_BOOKSHELVES["Stopped Reading"], 0),
        }

    async def count_shelf(self, key: READING_LOG_KEYS) -> int:
        username = self.user.get_username()
        assert username
        shelf_id = Bookshelves.PRESET_BOOKSHELVES[self.READING_LOG_KEY_TO_SHELF[key]]
        return await Bookshelves.count_user_books_on_shelf(username, shelf_id)

    async def get_works_async(
        self,
        key: READING_LOG_KEYS,
        page: int = 1,
        limit: int = RESULTS_PER_PAGE,
        sort: str = "created",
        sort_order: str = "desc",
        q: str = "",
        year: int | None = None,
        fq: list[str] | None = None,
    ) -> LoggedBooksData:
        """
        Get works for want-to-read, currently-reading, already-read, and stopped-reading as
        determined by {key}.

        See LoggedBooksData for specifics on what's returned.
        """
        shelf = self.READING_LOG_KEY_TO_SHELF[key]

        logged_books: LoggedBooksData = await Bookshelves.get_users_logged_books(
            self.user.get_username(),
            bookshelf_id=Bookshelves.PRESET_BOOKSHELVES[shelf],
            page=page,
            limit=limit,
            sort=READING_LOG_SORTS.get(sort_order, "created desc"),
            checkin_year=year,
            q=q,
            fq=fq,
        )

        return logged_books

    get_works = async_bridge.wrap(get_works_async)

    async def get_owned_works_async(
        self,
        page: int = 1,
        limit: int = RESULTS_PER_PAGE,
        sort_order: str = "desc",
        q: str = "",
        fq: list[str] | None = None,
    ) -> LoggedBooksData:
        """The books the user owns (#7293) — the Owned shelf, orthogonal to read status."""
        return await Bookshelves.get_users_logged_books(
            self.user.get_username(),
            bookshelf_id=Bookshelves.OWNED_BOOKSHELF_ID,
            page=page,
            limit=limit,
            sort=READING_LOG_SORTS.get(sort_order, "created desc"),
            q=q,
            fq=fq,
        )

    get_owned_works = async_bridge.wrap(get_owned_works_async)


_WORK_KEY = re.compile(r"^/works/OL\d+W$")
# Solr indexes an edition with no work as a "fake work": the edition's own OLID under /works/.
_ORPHAN_KEY = re.compile(r"^/works/(OL\d+M)$")


def work_key_of(doc) -> str | None:
    """The work behind a doc: a work, an edition with its work, or an edition a carousel handed a `work_key`; None for anything else (an author, a subject)."""
    if not hasattr(doc, "get"):
        return key if _WORK_KEY.match(key := str(getattr(doc, "key", ""))) else None
    if work_key := doc.get("work_key"):
        return work_key if _WORK_KEY.match(work_key) else None
    key = doc.get("key")
    if not key:
        return None
    if key.startswith("/works/"):
        return key if _WORK_KEY.match(key) else None
    if key.startswith("/books/") and (works := doc.get("works")):
        work = works[0]
        return work.key if hasattr(work, "key") else work.get("key")
    return None


def edition_key_of(doc) -> str | None:
    """The edition a shelf change records: the doc itself when it is one, the edition a Solr result selected, or the one the reader logged."""
    if not hasattr(doc, "get"):
        return None
    key = doc.get("key") or ""
    if key.startswith("/books/"):
        return key
    # Solr hands editions as a list, or as a dict holding `docs`. On a work
    # Thing it is a lazy backreference query, which is skipped.
    editions = doc.get("editions") or []
    if isinstance(editions, dict):
        editions = editions.get("docs") or []
    if isinstance(editions, list | tuple) and editions:
        return editions[0].get("key")
    if logged := doc.get("logged_edition"):
        return logged
    if olids := doc.get("edition_key"):
        return f"/books/{olids[0]}"
    return None


def list_seed_of(doc) -> str | None:
    """A seed with no work to shelve but a list to join: an author, or an edition on its own."""
    key = doc.get("key") if hasattr(doc, "get") else None
    if not key:
        return None
    if orphan := _ORPHAN_KEY.match(key):
        return f"/books/{orphan.group(1)}"
    return key if key.startswith(("/authors/", "/books/")) else None


def _shelf_title_of(doc) -> str:
    """The work's title when an edition carries its work, else the doc's own title or name."""
    key = doc.get("key") or ""
    # An author's `title` is an honorific ("OBE"), and their `works` a lazy query.
    if key.startswith("/authors/"):
        return doc.get("name") or ""
    if key.startswith("/books/") and (works := doc.get("works")) and (title := works[0].get("title")):
        return title
    return doc.get("title") or ""


@public
def shelf_ids() -> dict[str, int]:
    """The preset shelves' ids keyed by URL slug: `{"want-to-read": 1, "currently-reading": 2, ...}`."""
    return {name.replace("_", "-"): shelf_id for name, shelf_id in Bookshelves.PRESET_BOOKSHELVES_JSON.items()}


@public
def shelf_button_for(
    doc,
    variant: str = "split",
    reading_states: dict[str, ReadingState] | None = None,
    async_load: bool = False,
    size: str | None = None,
    slot: str | None = None,
) -> str:
    """The `<ol-shelf-button>` for a doc, Solr or Infogami: a work or an edition to shelve, or an
    author or orphaned edition that can only join a list (`lists-only`). Empty for anything else.

    `reading_states` is the page's `get_reading_states()`; left out, the button looks its own up.
    `async_load` renders the button without the reader's key and state, for HTML that is not
    per-reader (carousel cards, which are cached or fetched lazily); book-state.js fills both in.
    `size="large"` is the `icon` badge for a book page's big cover.
    `slot` places the button in a host's named slot, e.g. `<ol-book-cover>`'s "overlay".
    """
    work_key = work_key_of(doc)
    seed_key = work_key or list_seed_of(doc)
    if not seed_key:
        return ""
    user = None if async_load else accounts.get_current_user()
    user_key = user.key if user else ""
    state: ReadingState | dict[str, Any] = {}
    if work_key and not async_load:
        states = reading_states if reading_states is not None else get_reading_states(user, [doc])
        state = states.get(work_key) or {}
    return render_jinja_template(
        "my_books/shelf_button.html.jinja",
        variant=variant,
        size=size,
        work_key=seed_key,
        title=_shelf_title_of(doc),
        edition_key=edition_key_of(doc) if work_key else None,
        user_key=user_key,
        state=state,
        hydrated=not async_load,
        lists_only=not work_key,
        slot=slot,
    )


def _work_ids_by_key(docs) -> dict[int, str]:
    """Numeric work ids -> work keys, for the works `docs` carry."""
    keys = {key for doc in docs if (key := work_key_of(doc))}
    return {int(extract_numeric_id_from_olid(key)): key for key in keys}


def _keyed_reading_states(by_id: dict[int, str], states: dict[int, ReadingState]) -> dict[str, ReadingState]:
    return {by_id[work_id]: state for work_id, state in states.items()}


async def get_reading_states_async(user: User | ShellUser | None, docs) -> dict[str, ReadingState]:
    """`get_reading_states`, awaited: for a caller already on an event loop (FastAPI).

    The sync one waits on `async_bridge`'s own loop thread, which from a coroutine
    stalls every other request the worker is serving for the round trip.
    """
    if not user:
        return {}
    by_id = _work_ids_by_key(docs)
    states = await get_reading_state(user.key.split("/")[-1], list(by_id))
    return _keyed_reading_states(by_id, states)


@public
def get_reading_states(user: User | ShellUser | None, docs) -> dict[str, ReadingState]:
    """`user`'s shelf, rating and last finish date for the works in `docs`, keyed by work key.

    Empty when `user` is None (signed out). Call once per page of rows and pass the result down.
    Never call from a coroutine: this blocks (see `get_reading_states_async`).
    """
    if not user:
        return {}
    by_id = _work_ids_by_key(docs)
    states = get_reading_state_sync(user.key.split("/")[-1], list(by_id))
    return _keyed_reading_states(by_id, states)


class PatronBooknotes:
    """Manages the patron's book notes and observations"""

    def __init__(self, user: User) -> None:
        self.user = user
        self.username = user.key.split("/")[-1]

    def get_notes(self, limit: int = RESULTS_PER_PAGE, page: int = 1) -> list:
        notes = [web.storage(entry) for entry in Booknotes.get_notes_grouped_by_work_sync(self.username, limit=limit, page=page)]

        work_keys = [f"/works/OL{entry['work_id']}W" for entry in notes]
        works = {w.key: w for w in site.get().get_many(work_keys)} if work_keys else {}

        for entry in notes:
            entry["notes"] = {i["edition_id"]: i["notes"] for i in entry["notes"]}

        all_edition_keys = {
            f"/books/OL{edition_id}M": edition_id for entry in notes for edition_id in entry["notes"] if edition_id != Booknotes.NULL_EDITION_VALUE
        }
        edition_keys = list(all_edition_keys)
        editions = {edition.key: edition for edition in site.get().get_many(edition_keys)} if edition_keys else {}

        for work_key, entry in zip(work_keys, notes):
            entry["work_key"] = work_key
            entry["work"] = works.get(work_key)
            entry["work_details"] = self._get_work_details(entry["work"])
            entry["editions"] = {
                edition_id: editions.get(f"/books/OL{edition_id}M") for edition_id in entry["notes"] if edition_id != Booknotes.NULL_EDITION_VALUE
            }
        return notes

    def get_observations(self, limit: int = RESULTS_PER_PAGE, page: int = 1) -> list:
        observations = Observations.get_observations_grouped_by_work(self.username, limit=limit, page=page)

        for entry in observations:
            entry["work_key"] = f"/works/OL{entry['work_id']}W"
            entry["work"] = self._get_work(entry["work_key"])
            entry["work_details"] = self._get_work_details(entry["work"])
            ids = {}
            for item in entry["observations"]:
                ids[item["observation_type"]] = item["observation_values"]
            entry["observations"] = convert_observation_ids(ids)
        return observations

    def _get_work(self, work_key: str) -> Work | None:
        return site.get().get(work_key)

    def _get_work_details(self, work: Work) -> dict[str, list[str] | str | int | None]:
        author_keys = [a.author.key for a in work.get("authors", [])]

        return {
            "cover_url": (work.get_cover_url("S") or "https://openlibrary.org/static/images/icons/avatar_book-sm.png"),
            "title": work.get("title"),
            "authors": [a.name for a in site.get().get_many(author_keys)],
            "first_publish_year": work.first_publish_year or None,
        }

    @classmethod
    def get_counts(cls, username: str) -> dict[str, int]:
        return {
            "notes": Booknotes.count_works_with_notes_by_user_sync(username),
            "observations": Observations.count_distinct_observations(username),
        }


class ActivityFeed:
    @classmethod
    def get_activity_feed(cls, username):
        """Returns up to three of the most recent events from one of two feeds.
        If the given user is not following others, the feed will contain recently
        logged books.  Otherwise, the feed will contain events from the patron's
        `PubSub.get_feed` results.
        """
        following = PubSub.is_following_sync(username)
        if following:
            feed = cls.get_cached_pub_sub_feed(username)
        else:
            feed = cls.get_cached_trending_feed(username)

        return feed or [], following

    @classmethod
    def get_pub_sub_feed(cls, username):
        feed = PubSub.get_feed_sync(username, limit=3)
        return feed

    @classmethod
    def get_cached_pub_sub_feed(cls, username):
        five_minutes = 5 * dateutil.MINUTE_SECS
        mc = memcache_memoize(
            cls.get_pub_sub_feed,
            key_prefix="mybooks.pubsub.feed",
            timeout=five_minutes,
            prethread=caching_prethread(),
        )
        results = mc(username)

        for r in results:
            if isinstance(r["created"], str):  # `datetime` objects are stored in cache as strings
                # Update `created` to datetime, which is the type expected by `datestr` (called in card template)
                r["created"] = datetime.fromisoformat(r["created"])
        return results

    @classmethod
    def get_trending_feed(cls, username):
        def has_public_reading_log(_username):
            if acct := OpenLibraryAccount.get_by_username(_username):
                user = acct.get_user()
                return user and user.preferences().get("public_readlog", "no") == "yes"
            return False

        logged_books = Bookshelves.get_recently_logged_books(
            shelf_ids=[
                Bookshelves.PRESET_BOOKSHELVES["Want to Read"],
                Bookshelves.PRESET_BOOKSHELVES["Currently Reading"],
                Bookshelves.PRESET_BOOKSHELVES["Already Read"],
            ],
            limit=10,
        )
        Bookshelves.add_solr_works(logged_books)

        feed = []
        for idx, item in enumerate(logged_books):
            if item["work"] and item["username"] != username and has_public_reading_log(item["username"]):
                feed.append(item)
            if len(feed) > 2:
                break

        return feed

    @classmethod
    def get_cached_trending_feed(cls, username):
        five_minutes = 5 * dateutil.MINUTE_SECS
        mc = memcache_memoize(
            cls.get_trending_feed,
            key_prefix="mybooks.trending.feed",
            timeout=five_minutes,
            prethread=caching_prethread(),
        )
        results = mc(username)

        for r in results:
            if isinstance(r["created"], str):  # `datetime` objects are stored in cache as strings
                r["created"] = datetime.fromisoformat(r["created"])
        return results
