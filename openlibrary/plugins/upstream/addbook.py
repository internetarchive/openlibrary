"""Handlers for adding and editing books."""

import csv
import datetime as dt
import io
import logging
import re
import urllib.parse
from typing import TYPE_CHECKING, Literal, NoReturn, overload

import web

from infogami import config
from infogami.core.db import ValidationException
from infogami.infobase.client import ClientException
from infogami.utils import delegate
from infogami.utils.view import add_flash_message, safeint
from openlibrary import accounts
from openlibrary.contribute import pitch
from openlibrary.core.helpers import uniq
from openlibrary.core.tags import GENRES, get_tags_of_type, work_tag_keys
from openlibrary.i18n import gettext as _
from openlibrary.plugins.recaptcha import recaptcha
from openlibrary.plugins.upstream import spamcheck, utils
from openlibrary.plugins.upstream.covers import copy_scan_cover
from openlibrary.plugins.upstream.table_of_contents import TocParseError
from openlibrary.plugins.upstream.utils import fuzzy_find, is_http_url, render_template
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils.dateutil import DAY_SECS
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from web.webapi import SeeOther

    from openlibrary.core.lists.model import List, Series
    from openlibrary.plugins.upstream.models import Author, Edition, Work

logger = logging.getLogger("openlibrary.book")


def add_edit_saved_flash(*book_keys: str) -> None:
    """Thank the editor on the page the save lands on and, at most once a day, name the Tasks projects there."""
    payload = ""
    try:
        if pitch.wanted(web.cookies()) and (payload := pitch.encode(book_keys)):
            web.setcookie(pitch.SEEN_COOKIE, "1", expires=DAY_SECS)
    except Exception:
        # The edit is already saved; a cache that can't be read only costs the pitch.
        logger.exception("Could not build the Tasks pitch")
    add_flash_message(pitch.FLASH_TYPE, payload)


def is_valid_web_book_url(url: str) -> bool:
    """Blank, or an absolute http(s) URL with a host."""
    if not url:
        return True
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def can_add_web_book_url() -> bool:
    """Only librarians see the Book URL field; spam accounts post it directly to plant links."""
    user = accounts.get_current_user()
    return bool(user and user.is_librarian_or_higher())


def can_edit_ocaid() -> bool:
    """Whether the current user may add, change or remove an edition's ocaid. See `User.can_edit_ocaid`."""
    user = accounts.get_current_user()
    return bool(user and user.can_edit_ocaid())


def get_recaptcha():
    def recaptcha_exempt() -> bool:
        """Trusted users, librarians, admins and accounts over 30 days old skip the captcha."""
        user = accounts.get_current_user()
        account = user and user.get_account()

        if not (user and account):
            return False

        if account.has_tag("trusted-user") or user.is_admin() or user.is_librarian():
            return True

        create_dt = account.creation_time()
        now_dt = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        delta = now_dt - create_dt
        return delta.days > 30

    if not recaptcha_exempt():
        public_key = config.plugin_recaptcha.public_key
        private_key = config.plugin_recaptcha.private_key
        return recaptcha.Recaptcha(public_key, private_key)
    else:
        return None


def make_author(key: str, name: str) -> Author:
    """
    Use author_key and author_name and return an Author.

    >>> _ = getfixture("mock_site")
    >>> make_author("OL123A", "Samuel Clemens")
    <Author: '/authors/OL123A'>
    """
    key = "/authors/" + key
    return site.get().new(key, {"key": key, "type": {"key": "/type/author"}, "name": name})


def make_work(doc: dict[str, str | list]) -> web.Storage:
    """
    Take a dictionary and make it a work of web.Storage format. This is used as a
    wrapper for results from solr.select() when adding books from /books/add and
    checking for existing works or editions.
    """

    w = web.storage(doc)

    w.authors = [make_author(key, name) for key, name in zip(doc.get("author_key", []), doc.get("author_name", []))]

    w.cover_url = "/static/images/icons/avatar_book-sm.png"
    w.setdefault("ia", [])
    w.setdefault("first_publish_year", None)
    return w


@overload
def new_doc(type_: Literal["/type/author"], **data) -> Author: ...


@overload
def new_doc(type_: Literal["/type/edition"], **data) -> Edition: ...


@overload
def new_doc(type_: Literal["/type/work"], **data) -> Work: ...


@overload
def new_doc(type_: Literal["/type/list"], **data) -> List: ...


@overload
def new_doc(type_: Literal["/type/series"], **data) -> Series: ...


def new_doc(type_: str, **data) -> Author | Edition | Work | List | Series:
    """
    Create an new OL doc item.
    :param str type_: object type e.g. /type/edition
    :return: the newly created document
    """
    if type_ in ("/type/list", "/type/series"):
        # When lists were created they didn't have their sequence registered correctly,
        # so we need to do this a bit differently
        next_value = site.get().seq.next_value("list")
        key = f"/{type_.rsplit('/', maxsplit=1)[-1]}/OL{next_value}L"
    else:
        key = site.get().new_key(type_)
    data["key"] = key
    data["type"] = {"key": type_}
    return site.get().new(key, data)


class DocSaveHelper:
    """Simple utility to collect the saves and save them together at the end."""

    def __init__(self):
        self.docs = []

    def save(self, doc) -> None:
        """Adds the doc to the list of docs to be saved."""
        if not isinstance(doc, dict):  # thing
            doc = doc.dict()
        self.docs.append(doc)

    def commit(self, **kw) -> None:
        """Saves all the collected docs."""
        if self.docs:
            site.get().save_many(self.docs, **kw)

    def create_authors_from_form_data(self, authors: list[dict], author_names: list[str], _test: bool = False) -> bool:
        """
        Create any __new__ authors in the provided array. Updates the authors
        dicts _in place_ with the new key.
        :param list[dict] authors: e.g. [{author: {key: '__new__'}}]
        :return: Whether new author(s) were created
        """
        created = False
        for author_dict, author_name in zip(authors, author_names):
            if author_dict["author"]["key"] == "__new__":
                created = True
                if not _test:
                    doc = new_doc("/type/author", name=author_name)
                    self.save(doc)
                    author_dict["author"]["key"] = doc.key
        return created

    def create_series_from_form_data(self, series: list[dict], series_names: list[str], _test: bool = False) -> bool:
        """
        Create any __new__ series in the provided array. Updates the series
        dicts _in place_ with the new key.
        :param list[dict] series: e.g. [{series: {key: '__new__'}}]
        :return: Whether new series(s) were created
        """
        created = False
        for series_dict, series_name in zip(series, series_names):
            if series_dict["series"]["key"] == "__new__":
                created = True
                if not _test:
                    doc = new_doc("/type/series", name=series_name)
                    self.save(doc)
                    series_dict["series"]["key"] = doc.key
        return created


def encode_url_path(url: str) -> str:
    """Encodes the path part of the url to avoid issues with non-latin characters as
    non-latin characters was breaking `web.seeother`.

    >>> encode_url_path('/books/OL10M/Вас_ил/edit?mode=add-work')
    '/books/OL10M/%D0%92%D0%B0%D1%81_%D0%B8%D0%BB/edit?mode=add-work'
    >>> encode_url_path('')
    ''
    >>> encode_url_path('/')
    '/'
    >>> encode_url_path('/books/OL11M/进入该海域?mode=add-work')
    '/books/OL11M/%E8%BF%9B%E5%85%A5%E8%AF%A5%E6%B5%B7%E5%9F%9F?mode=add-work'
    """  # noqa: RUF002
    result = urllib.parse.urlparse(url)
    correct_path = "/".join(urllib.parse.quote(part) for part in result.path.split("/"))
    result = result._replace(path=correct_path)
    return result.geturl()


def safe_seeother(url: str) -> SeeOther:
    """Safe version of `web.seeother` which encodes the url path appropriately using
    `encode_url_path`."""
    return web.seeother(encode_url_path(url))


class addbook(delegate.page):
    path = "/books/add"

    def GET(self):
        """Main user interface for adding a book to Open Library."""

        if not self.has_permission():
            return safe_seeother(f"/account/login?redirect={self.path}")

        i = web.input(work=None, author=None)
        work = i.work and site.get().get(i.work)
        author = i.author and site.get().get(i.author)

        # pre-filling existing author(s) if adding new edition from existing work page
        authors = (work and work.authors) or []
        if work and authors:
            authors = [a.author for a in authors]
        # pre-filling existing author if adding new work from author page
        if author and author not in authors:
            authors.append(author)

        return render_template("books/add", work=work, authors=authors, recaptcha=get_recaptcha())

    def has_permission(self) -> bool:
        """
        Can a book be added?
        """
        return site.get().can_write("/books/add")

    def POST(self):
        i = web.input(
            title="",
            book_title="",
            publisher="",
            publish_date="",
            id_name="",
            id_value="",
            web_book_url="",
            _test="false",
        )
        i.title = i.book_title

        if spamcheck.is_spam(i, allow_privileged_edits=True):
            return render_template("message.html", "Oops", "Something went wrong. Please try again later.")

        i.web_book_url = i.web_book_url.strip()
        if not is_valid_web_book_url(i.web_book_url):
            return render_template("message.html", _("Invalid Book URL"), _("Please enter a valid URL starting with http:// or https://"))

        if i.id_name == "ocaid" and i.id_value and not can_edit_ocaid():
            return render_template("message.html", _("Permission denied"), _("You are not allowed to add an Internet Archive ID."))

        if i.web_book_url and not can_add_web_book_url():
            return render_template("message.html", _("Permission denied"), _("You are not allowed to add a Book URL."))

        # After the cheap checks, so a typo there doesn't spend the single-use captcha token.
        recap = get_recaptcha()
        # Fail closed: bots flood new books during reCAPTCHA outages, and a new account can wait.
        if recap and not recap.validate_response(i.get("g-recaptcha-response"), web.ctx.ip, fail_open=False):
            return render_template(
                "message.html",
                "Recaptcha solution was incorrect",
                'Please <a href="javascript:history.back()">go back</a> and try again.',
            )

        i = utils.unflatten(i)
        # create_authors_from_form_data zips these two lists, so they must be filtered together.
        author_rows = [
            (author, name) for author, name in zip(i.get("authors") or [], i.get("author_names") or []) if author.get("author", {}).get("key", "").strip()
        ]
        i.authors = [author for author, _ in author_rows]
        i.author_names = [name for _, name in author_rows]
        saveutil = DocSaveHelper()
        created_author = saveutil.create_authors_from_form_data(i.authors, i.author_names, _test=i._test == "true")
        match = None if created_author else self.find_matches(i)

        if i._test == "true" and not isinstance(match, list):
            if match:
                return f'Matched <a href="{match.key}">{match.key}</a>'
            else:
                return "No match found"

        if isinstance(match, list):
            # multiple matches
            # The choice re-posts here, and captcha tokens are single-use, so it needs its own.
            return render_template("books/check", i, match, recaptcha=recap)

        elif match and match.key.startswith("/books"):
            # work match and edition match, match is an Edition
            if i.web_book_url:
                match.provider = [{"url": i.web_book_url, "format": "web"}]
            return self.work_edition_match(match)

        elif match and match.key.startswith("/works"):
            # work match but not edition
            work = match
            return self.work_match(saveutil, work, i)
        else:
            # no match
            return self.no_match(saveutil, i)

    def find_matches(self, i: web.utils.Storage) -> Work | Edition | list[web.utils.Storage] | None:
        """
        Tries to find an edition, or work, or multiple work candidates that match the
        given input data.

        Case#1: No match. None is returned.
        Case#2: Work match but not edition. Work is returned.
        Case#3: Work match and edition match. Edition is returned
        Case#4: Multiple work match. List of works is returned.

        :param web.utils.Storage i: addbook user supplied formdata
        :return: None or Work or Edition or list of Works (as Storage objects) that are
                 likely matches.
        """

        i.publish_year = i.publish_date and self.extract_year(i.publish_date)
        author_key = i.authors[0].author.key if i.authors else ""

        # work is set from the templates/books/check.html page.
        work_key = i.get("work")

        # work_key is set to none-of-these when user selects none-of-these link.
        if work_key == "none-of-these":
            return None  # Case 1, from check page

        work = work_key and site.get().get(work_key)
        if work:
            edition = self.try_edition_match(
                work=work,
                publisher=i.publisher,
                publish_year=i.publish_year,
                id_name=i.id_name,
                id_value=i.id_value,
            )
            return edition or work  # Case 3 or 2, from check page

        edition = self.try_edition_match(
            title=i.title,
            author_key=author_key,
            publisher=i.publisher,
            publish_year=i.publish_year,
            id_name=i.id_name,
            id_value=i.id_value,
        )

        if edition:
            return edition  # Case 2 or 3 or 4, from add page

        solr = get_solr()
        # Less exact solr search than try_edition_match(), search by supplied title and author only.
        result = solr.select(
            {"title": i.title, "author_key": author_key.split("/")[-1]},
            doc_wrapper=make_work,
            q_op="AND",
            request_label="ADD_BOOK_MATCH",
        )

        if result.num_found == 0:
            return None  # Case 1, from add page
        elif result.num_found == 1:
            return result.docs[0]  # Case 2
        else:
            return result.docs  # Case 4

    def extract_year(self, value: str) -> str | None:
        """
        Extract just the 4 digit year from a date string.

        :param str value: A freeform string representing a publication date.
        :return: a four digit year
        """
        m = re.compile(r"(\d\d\d\d)").search(value)
        return m and m.group(1)

    def try_edition_match(
        self,
        work: web.Storage | None = None,
        title: str | None = None,
        author_key: str | None = None,
        publisher: str | None = None,
        publish_year: str | None = None,
        id_name: str | None = None,
        id_value: str | None = None,
    ) -> Edition | list[web.Storage] | None:
        """
        Searches solr for potential edition matches.

        :param str author_key: e.g. /author/OL1234A
        :param str publish_year: yyyy
        :param str id_name: from list of values in mapping below
        :return: None, an Edition, or a list of Works (as web.Storage objects)
        """
        # insufficient data
        if not publisher and not publish_year and not id_value:
            return None

        q: dict = {}
        work and q.setdefault("key", work.key.split("/")[-1])
        title and q.setdefault("title", title)
        author_key and q.setdefault("author_key", author_key.split("/")[-1])
        publisher and q.setdefault("publisher", publisher)
        # There are some errors indexing of publish_year. Use publish_date until it is fixed
        publish_year and q.setdefault("publish_date", publish_year)

        mapping = {
            "isbn_10": "isbn",
            "isbn_13": "isbn",
            "lccn": "lccn",
            "oclc_numbers": "oclc",
            "ocaid": "ia",
        }
        if id_value and id_name in mapping:
            if id_name.startswith("isbn"):
                id_value = id_value.replace("-", "")
            q[mapping[id_name]] = id_value

        solr = get_solr()
        result = solr.select(q, doc_wrapper=make_work, q_op="AND", request_label="ADD_BOOK_MATCH")

        if len(result.docs) > 1:
            # found multiple work matches
            return result.docs
        elif len(result.docs) == 1:
            # found one work match
            work = result.docs[0]
            publisher = publisher and fuzzy_find(publisher, work.publisher, stopwords=("publisher", "publishers", "and"))

            editions = site.get().get_many(["/books/" + key for key in work.edition_key])
            for e in editions:
                if publisher and (not e.publishers or e.publishers[0] != publisher):
                    continue
                if publish_year and (not e.publish_date or publish_year != self.extract_year(e.publish_date)):
                    continue
                if id_value and id_name in mapping:  # noqa: SIM102
                    if id_name not in e or id_value not in e[id_name]:
                        continue
                # return the first good likely matching Edition
                return e

        return None

    def work_match(self, saveutil: DocSaveHelper, work: Work, i: web.utils.Storage) -> NoReturn:
        """
        Action for when a work, but not edition, is matched.
        Saves a new edition of work, created form the formdata i.
        Redirects the user to the newly created edition page in edit
        mode to add more details.

        :param Work work: the matched work for this book
        :param web.utils.Storage i: user supplied book formdata
        """
        edition = self._make_edition(work, i)

        saveutil.save(edition)
        comment = utils.get_message("comment_add_book")
        saveutil.commit(comment=comment, action="add-book")
        copy_scan_cover(edition, user=accounts.get_current_user())

        raise safe_seeother(edition.url("/edit?mode=add-book"))

    def work_edition_match(self, edition: Edition) -> NoReturn:
        """
        Action for when an exact work and edition match have been found.
        Redirect user to the found item's edit page to add any missing details.
        """
        raise safe_seeother(edition.url("/edit?mode=found"))

    def no_match(self, saveutil: DocSaveHelper, i: web.utils.Storage) -> NoReturn:
        """
        Action to take when no matches are found.
        Creates and saves both a Work and Edition.
        Redirects the user to the work/edition edit page
        in `add-work` mode.
        """
        # Any new author has been created and added to
        # saveutil, and author_key added to i
        work_data = {"title": i.title}
        if i.authors:
            work_data["authors"] = i.authors
        work = new_doc("/type/work", **work_data)

        edition = self._make_edition(work, i)

        saveutil.save(work)
        saveutil.save(edition)

        comment = utils.get_message("comment_add_book")
        saveutil.commit(action="add-book", comment=comment)
        copy_scan_cover(edition, user=accounts.get_current_user())

        raise safe_seeother(edition.url("/edit?mode=add-work"))

    def _make_edition(self, work: Work, i: web.utils.Storage) -> Edition:
        """
        Uses formdata 'i' to create (but not save) an edition of 'work'.
        """
        edition = new_doc(
            "/type/edition",
            works=[{"key": work.key}],
            title=i.title,
            publishers=[i.publisher],
            publish_date=i.publish_date,
        )
        if i.get("web_book_url"):
            edition.set_provider_data({"url": i.web_book_url, "format": "web"})
        if i.get("id_name") and i.get("id_value"):
            edition.set_identifiers([{"name": i.id_name, "value": i.id_value}])
        return edition


# remove existing definitions of addbook and addauthor
delegate.pages.pop("/addbook", None)
delegate.pages.pop("/addauthor", None)


class addbook(delegate.page):  # type: ignore[no-redef] # noqa: F811
    def GET(self):
        raise web.redirect("/books/add")


class addauthor(delegate.page):
    def GET(self):
        raise web.redirect("/authors")


def trim_value(value):
    """Trim strings, lists and dictionaries to remove empty/None values.

    >>> trim_value("hello ")
    'hello'
    >>> trim_value("")
    >>> trim_value([1, 2, ""])
    [1, 2]
    >>> trim_value({'x': 'a', 'y': ''})
    {'x': 'a'}
    >>> print(trim_value({'x': [""]}))
    None
    """
    if isinstance(value, str):
        value = value.strip()
        return value or None
    elif isinstance(value, list):
        value = [v2 for v in value for v2 in [trim_value(v)] if v2 is not None]
        return value or None
    elif isinstance(value, dict):
        value = {k: v2 for k, v in value.items() for v2 in [trim_value(v)] if v2 is not None}
        return value or None
    else:
        return value


def trim_doc(doc):
    """Replace empty values in the document with Nones."""
    return web.storage((k, trim_value(v)) for k, v in doc.items() if k[:1] not in "_{")


# Work fields the edit form posts as one input per value; web.input() would keep only the last.
MULTI_VALUE_WORK_FIELDS = ("genres",)


def edit_form_input() -> web.Storage:
    """The edit form's data, with the multi-value fields it posted as lists. A field it didn't post stays absent, so the save leaves it alone."""
    i = web.input()
    for name in (f"work--{f}" for f in MULTI_VALUE_WORK_FIELDS):
        if name in i:
            i[name] = web.input(**{name: []})[name]
    return i


def validate_links(links) -> None:
    if any(link.get("url") and not is_http_url(link.get("url")) for link in links or []):
        raise ValidationException(_("Links must be web addresses that start with http:// or https://."))


class SaveBookHelper:
    """Helper to save edition and work using the form data coming from edition edit and work edit pages.

    This does the required trimming and processing of input data before saving.
    """

    def __init__(self, work: Work | None, edition: Edition | None):
        """
        :param Work|None work: None if editing an orphan edition
        :param Edition|None edition: None if just editing work
        """
        self.work = work
        self.edition = edition

    def save(self, formdata: web.Storage) -> None:
        """
        Update work and edition documents according to the specified formdata.
        """
        comment = formdata.pop("_comment", "")

        user = accounts.get_current_user()
        delete = user and user.is_super_librarian_or_higher() and formdata.pop("_delete", "")

        formdata = utils.unflatten(formdata)

        if not (user and user.is_super_librarian_or_higher()):
            # Which work an edition belongs to is restricted to super librarians
            # and admins: the field was routinely used in place of reporting a
            # duplicate, or to repurpose a work record, which leaves works with
            # common titles impossible to tell apart once their editions are
            # gone. The edit form hides it for everyone else; pinning the value
            # here means a hand-crafted POST cannot do what the form will not.
            #
            # This runs before process_input() on purpose: use_work_edits()
            # reads formdata.edition.works, so pinning afterwards would leave
            # that check comparing a work key the patron does not get to pick.
            self.keep_current_work(formdata)

        work_data, edition_data = self.process_input(formdata)

        saveutil = DocSaveHelper()
        had_ocaid = bool(self.edition and self.edition.get("ocaid"))

        if delete:
            if self.edition:
                self.delete(self.edition.key, comment=comment)

            if self.work and self.work.edition_count == 0:
                self.delete(self.work.key, comment=comment)
            return

        just_editing_work = edition_data is None
        if work_data:
            # Create any new authors that were added
            saveutil.create_authors_from_form_data(work_data.get("authors") or [], formdata.get("authors") or [])

            # Ditto for series
            saveutil.create_series_from_form_data(work_data.get("series") or [], formdata.get("series") or [])

            if not just_editing_work:
                # Mypy misses that "not just_editing_work" means there is edition data.
                assert self.edition
                # Handle orphaned editions
                new_work_key = (edition_data.get("works") or [{"key": None}])[0]["key"]
                if self.work is None and (new_work_key is None or new_work_key == "__new__"):
                    # i.e. not moving to another work, create empty work
                    self.work = self.new_work(self.edition)
                    edition_data.works = [{"key": self.work.key}]
                    work_data.key = self.work.key
                elif self.work is not None and new_work_key is None:
                    # we're trying to create an orphan; let's not do that
                    edition_data.works = [{"key": self.work.key}]
            if self.work is not None:
                work_identifiers = work_data.pop("identifiers", {})
                self.work.set_identifiers(work_identifiers)
                self.work.update(work_data)
                saveutil.save(self.work)

        if self.edition and edition_data:
            # Create a new work if so desired
            new_work_key = (edition_data.get("works") or [{"key": None}])[0]["key"]
            if new_work_key == "__new__" and self.work is not None:
                new_work = self.new_work(self.edition)
                edition_data.works = [{"key": new_work.key}]

                new_work_options = formdata.get(
                    "new_work_options",
                    {
                        "copy_authors": "no",
                        "copy_subjects": "no",
                    },
                )

                if new_work_options.get("copy_authors") == "yes" and self.work.authors:
                    new_work.authors = self.work.authors
                if new_work_options.get("copy_subjects") == "yes":
                    for field in (
                        "subjects",
                        "subject_places",
                        "subject_times",
                        "subject_people",
                    ):
                        if val := getattr(self.work, field, None):
                            new_work[field] = val

                self.work = new_work
                saveutil.save(self.work)

            identifiers = edition_data.pop("identifiers", [])
            self.edition.set_identifiers(identifiers)

            classifications = edition_data.pop("classifications", [])
            self.edition.set_classifications(classifications)

            self.edition.set_physical_dimensions(edition_data.pop("physical_dimensions", None))
            self.edition.set_weight(edition_data.pop("weight", None))
            try:
                self.edition.set_toc_text(edition_data.pop("table_of_contents", None))
            except TocParseError as e:
                raise ClientException("400 Bad Request", f"Table of contents parse error: {e}")

            if edition_data.pop("translation", None) != "yes":
                edition_data.translation_of = None
                edition_data.translated_from = None

            if "contributors" not in edition_data:
                self.edition.contributors = []

            providers = edition_data.pop("providers", [])
            self.edition.set_providers(providers)

            self.edition.update(edition_data)
            saveutil.save(self.edition)

        saveutil.commit(comment=comment, action="edit-book")
        if self.edition and edition_data and not had_ocaid:
            copy_scan_cover(self.edition, user=user)

    def keep_current_work(self, formdata: web.Storage) -> None:
        """Drop any attempt in ``formdata`` to move the edition to another work.

        Only an edition that already belongs to a work is pinned. An orphan has
        no work to be moved away from, so giving it one is not the misuse this
        guards against -- and leaving its form data alone keeps
        :func:`use_work_edits` answering as it always has.
        """
        if "edition" not in formdata:
            return

        current = [work.key for work in (self.edition.works or [])] if self.edition else []
        if not current:
            return

        formdata.edition.works = [web.storage(key=key) for key in current]

    @staticmethod
    def new_work(edition: Edition) -> Work:
        return new_doc(
            "/type/work",
            title=edition.get("title"),
            subtitle=edition.get("subtitle"),
            covers=edition.get("covers", []),
        )

    @staticmethod
    def delete(key, comment=""):
        doc = site.get().new(key, {"key": key, "type": {"key": "/type/delete"}})
        doc._save(comment=comment)

    def process_input(self, i):
        if "edition" in i:
            edition = self.process_edition(i.edition)
        else:
            edition = None

        if "work" in i and self.use_work_edits(i):
            work = self.process_work(i.work)
        else:
            work = None

        return work, edition

    def process_edition(self, edition):
        """Process input data for edition."""
        edition.publishers = edition.get("publishers", "").split(";")
        edition.publish_places = edition.get("publish_places", "").split(";")

        edition = trim_doc(edition)

        # A field left empty submits only its unit radio, or nothing at all.
        for field in ("physical_dimensions", "weight"):
            if list(edition.get(field) or []) == ["units"]:
                edition[field] = None

        for k in ["roles", "identifiers", "classifications"]:
            edition[k] = edition.get(k) or []

        validate_links(edition.get("links"))
        self._prevent_ocaid_deletion(edition)
        return edition

    def process_work(self, work: web.Storage) -> web.Storage:
        """
        Process input data for work.
        :param web.storage work: form data work info
        """

        def read_subject(subjects):
            """
            >>> list(read_subject("A,B,C,B")) == [u'A', u'B', u'C']   # str
            True
            >>> list(read_subject(r"A,B,C,B")) == [u'A', u'B', u'C']  # raw
            True
            >>> list(read_subject(u"A,B,C,B")) == [u'A', u'B', u'C']  # Unicode
            True
            >>> list(read_subject(""))
            []
            """
            if not subjects:
                return
            f = io.StringIO(subjects.replace("\r\n", ""))
            dedup = set()
            for s in next(csv.reader(f, dialect="excel", skipinitialspace=True)):
                if s.casefold() not in dedup:
                    yield s
                    dedup.add(s.casefold())

        work.subjects = list(read_subject(work.get("subjects", "")))
        work.subject_places = list(read_subject(work.get("subject_places", "")))
        work.subject_times = list(read_subject(work.get("subject_times", "")))
        work.subject_people = list(read_subject(work.get("subject_people", "")))
        # The form posts the chosen tag's key; "" clears it (trim_doc makes that None, which the save drops).
        if "literary_forms" in work:
            work.literary_forms = [{"key": work.literary_forms}] if work.literary_forms else None
        # The chips post one key each, plus an empty value so picking none clears the field.
        if "genres" in work:
            keys = [k for k in uniq(work.genres) if k]
            # Only the vocabulary's genres, or ones the work already had (a retired tag stays until someone removes it).
            allowed = {t.key for t in get_tags_of_type(GENRES)} | set(work_tag_keys(self.work, GENRES) if self.work else [])
            if any(k not in allowed for k in keys):
                raise ValidationException(_("Choose genres from the list."))
            work.genres = [{"key": k} for k in keys] or None
        if ": " in work.get("title", ""):
            work.title, work.subtitle = work.title.split(": ", 1)
        else:
            work.subtitle = None

        for k in ["excerpts", "links", "identifiers"]:
            work[k] = work.get(k, {})
        validate_links(work.links)

        # ignore empty authors
        work.authors = [a for a in work.get("authors", []) if a.get("author", {}).get("key", "").strip()]

        return trim_doc(work)

    def _prevent_ocaid_deletion(self, edition) -> None:
        if can_edit_ocaid():
            return

        # read ocaid from form data. A top-level `ocaid` field overrides the identifiers
        # list, since `save` applies it with `edition.update` after `set_identifiers`.
        ocaid = edition.get(
            "ocaid",
            next(
                (id_["value"] for id_ in edition.get("identifiers", []) if id_["name"] == "ocaid"),
                None,
            ),
        )

        # 'self.edition' is the edition doc from the db and 'edition' is the doc from formdata.
        # Adding an ocaid to an edition that has none counts as a change too.
        if self.edition and (self.edition.get("ocaid") or None) != (ocaid or None):
            logger.warning(
                "Attempt to change ocaid of %s from %r to %r.",
                self.edition.key,
                self.edition.get("ocaid"),
                ocaid,
            )
            raise ValidationException("Changing Internet Archive ID is not allowed.")

    @staticmethod
    def use_work_edits(formdata: web.Storage) -> bool:
        """
        Check if the form data's work OLID matches the form data's edition's work OLID.
        If they don't, then we ignore the work edits.
        :param web.storage formdata: form data (parsed into a nested dict)
        """
        if "edition" not in formdata:
            # No edition data -> just editing work, so work data matters
            return True

        has_edition_work = "works" in formdata.edition and formdata.edition.works and formdata.edition.works[0].key

        if has_edition_work:
            old_work_key = formdata.work.key
            new_work_key = formdata.edition.works[0].key
            return old_work_key == new_work_key
        else:
            # i.e. editing an orphan; so we care about the work
            return True


class book_edit(delegate.page):
    path = r"(/books/OL\d+M)/edit"

    def GET(self, key):
        i = web.input(v=None)
        v = i.v and safeint(i.v, None)

        if not site.get().can_write(key):
            web.ctx.status = "403 Forbidden"
            return render_template(
                "permission_denied",
                web.ctx.fullpath,
                "Permission denied to edit " + key + ".",
            )

        edition = site.get().get(key, v)
        if edition is None:
            raise web.notfound()

        work = (edition.works and edition.works[0]) or edition.make_work_from_orphaned_edition()

        return render_template("books/edit", work, edition, recaptcha=get_recaptcha())

    def POST(self, key):
        i = web.input(v=None, work_key=None, _method="GET")
        form_data = web.input()

        if spamcheck.is_spam(form_data, allow_privileged_edits=True):
            return render_template("message.html", "Oops", "Something went wrong. Please try again later.")

        recap = get_recaptcha()
        if recap and not recap.validate_response(form_data.get("g-recaptcha-response"), web.ctx.ip):
            return render_template(
                "message.html",
                "Recaptcha solution was incorrect",
                'Please <a href="javascript:history.back()">go back</a> and try again.',
            )
        v = i.v and safeint(i.v, None)
        edition = site.get().get(key, v)

        if edition is None:
            raise web.notfound()
        if edition.works:
            work = edition.works[0]
        else:
            work = None

        try:
            helper = SaveBookHelper(work, edition)
            helper.save(edit_form_input())

            add_edit_saved_flash(edition.key)

            if i.work_key and i.work_key.startswith("/works/"):
                url = i.work_key
            else:
                url = edition.url()

            raise safe_seeother(url)
        except ClientException as e:
            add_flash_message("error", e.args[-1] or e.json)
            return self.GET(key)
        except ValidationException as e:
            add_flash_message("error", str(e))
            return self.GET(key)


class work_edit(delegate.page):
    path = r"(/works/OL\d+W)/edit"

    def GET(self, key):
        i = web.input(v=None, _method="GET")
        v = i.v and safeint(i.v, None)

        if not site.get().can_write(key):
            web.ctx.status = "403 Forbidden"
            return render_template(
                "permission_denied",
                web.ctx.fullpath,
                "Permission denied to edit " + key + ".",
            )

        work = site.get().get(key, v)
        if work is None:
            raise web.notfound()

        return render_template("books/edit", work, recaptcha=get_recaptcha())

    def POST(self, key):
        i = web.input(v=None, _method="GET")
        form_data = web.input()

        if spamcheck.is_spam(form_data, allow_privileged_edits=True):
            return render_template("message.html", "Oops", "Something went wrong. Please try again later.")

        recap = get_recaptcha()

        if recap and not recap.validate_response(form_data.get("g-recaptcha-response"), web.ctx.ip):
            return render_template(
                "message.html",
                "Recaptcha solution was incorrect",
                'Please <a href="javascript:history.back()">go back</a> and try again.',
            )

        v = i.v and safeint(i.v, None)
        work = site.get().get(key, v)
        if work is None:
            raise web.notfound()

        try:
            helper = SaveBookHelper(work, None)
            helper.save(edit_form_input())
            add_edit_saved_flash()
            raise safe_seeother(work.url())
        except (ClientException, ValidationException) as e:
            add_flash_message("error", str(e))
            return self.GET(key)


class author_edit(delegate.page):
    path = r"(/authors/OL\d+A)/edit"

    def GET(self, key):
        if not site.get().can_write(key):
            web.ctx.status = "403 Forbidden"
            return render_template(
                "permission_denied",
                web.ctx.fullpath,
                "Permission denied to edit " + key + ".",
            )

        author = site.get().get(key)
        if author is None:
            raise web.notfound()
        return render_template("type/author/edit", author)

    def POST(self, key):
        if not accounts.get_current_user():
            raise web.unauthorized()
        author = site.get().get(key)
        if author is None:
            raise web.notfound()

        i = web.input(_comment=None)
        formdata = self.process_input(i)
        try:
            if not formdata:
                raise web.badrequest()
            elif "_save" in i:
                validate_links(formdata.links)
                author.update(formdata)
                author._save(comment=i._comment)
                raise safe_seeother(key)
            elif "_delete" in i:
                author = site.get().new(key, {"key": key, "type": {"key": "/type/delete"}})
                author._save(comment=i._comment)
                raise safe_seeother(key)
        except (ClientException, ValidationException) as e:
            add_flash_message("error", str(e))
            author.update(formdata)
            author["comment_"] = i._comment
            return render_template("type/author/edit", author)

    def process_input(self, i):
        i = utils.unflatten(i)
        if "author" in i:
            author = trim_doc(i.author)
            alternate_names = author.get("alternate_names", None) or ""
            author.alternate_names = uniq(
                [author.name] + [name.strip() for name in alternate_names.split("\n") if name.strip()],
            )[1:]
            author.links = author.get("links") or []
            return author


class daisy(delegate.page):
    path = "(/books/.*)/daisy"

    def GET(self, key):
        page = site.get().get(key)

        if not page:
            raise web.notfound()

        if page.ocaid:
            ia_item_url = f"https://archive.org/details/{urllib.parse.quote(page.ocaid, safe='')}"
            raise web.seeother(ia_item_url)

        return render_template("books/daisy", page)


class work_identifiers(delegate.view):
    # TODO: (cclauss) Fix typing in infogami.utils.delegate and remove type: ignore
    suffix = "identifiers"  # type: ignore[assignment]
    types = ["/type/edition"]  # type: ignore[assignment] # noqa: RUF012

    def POST(self, edition):
        if not accounts.get_current_user():
            raise web.unauthorized()
        saveutil = DocSaveHelper()
        i = web.input(isbn="")
        isbn = i.get("isbn")
        # Need to do some simple validation here. Perhaps just check if it's a number?
        if len(isbn) == 10:
            typ = "ISBN 10"
            data = [{"name": "isbn_10", "value": isbn}]
        elif len(isbn) == 13:
            typ = "ISBN 13"
            data = [{"name": "isbn_13", "value": isbn}]
        else:
            add_flash_message("error", "The ISBN number you entered was not valid")
            raise web.redirect(web.ctx.path)
        edition.set_identifiers(data)
        saveutil.save(edition)
        saveutil.commit(comment="Added an %s identifier." % typ, action="edit-book")
        add_flash_message("info", "Thank you very much for improving that record!")
        raise web.redirect(web.ctx.path)


def setup():
    """Do required setup."""
    pass
