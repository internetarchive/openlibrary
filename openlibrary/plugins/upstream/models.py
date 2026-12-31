import logging
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from functools import cached_property
from typing import cast

import web
from isbnlib import NotValidISBNError, canonical, mask

from infogami import config  # noqa: F401 side effects may be needed
from infogami.infobase import client
from infogami.utils.view import safeint  # noqa: F401 side effects may be needed
from openlibrary.core import ia, lending, models
from openlibrary.core.models import Image
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.table_of_contents import TableOfContents
from openlibrary.plugins.upstream.utils import MultiDict, get_identifier_config
from openlibrary.plugins.worksearch.code import (
    get_solr_edition_access,
    get_solr_edition_access_for_work,
    query_solr_editions_for_work,
    works_by_author,
    works_by_author_async,
)
from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.solr.solr_types import SolrDocument
from openlibrary.utils import (
    dateutil,  # noqa: F401 side effects may be needed
    uniq,
)
from openlibrary.utils.isbn import (
    isbn_10_to_isbn_13,
    isbn_13_to_isbn_10,
    normalize_isbn,
)
from openlibrary.utils.lccn import normalize_lccn
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.upstream")


def hydrate_editions(
    edition_keys: Iterable[str],
    *,
    ebook_access: dict[str, str | None] | None = None,
    query_db: bool = False,
    preserve_order: bool = False,
) -> list[Edition]:
    """Hydrate Edition records from Infobase and populate availability."""
    ordered_keys = uniq(edition_keys)
    editions = site.get().get_many(ordered_keys) if ordered_keys else []
    if preserve_order:
        rank = {key: idx for idx, key in enumerate(ordered_keys)}
        editions.sort(key=lambda ed: rank.get(ed.key, len(ordered_keys)))
    else:
        editions.sort(key=lambda ed: ed.get_publish_year() or -sys.maxsize, reverse=True)

    from openlibrary.book_providers import EbookAccess

    access_by_key: dict[str, str | None] = dict(ebook_access or {})
    # Availability comes from Solr's ebook_access, so a page never waits on archive.org for it;
    # load-availability.js checks in the browser whether borrowable copies are free.
    if not query_db and (missing := [ed.key for ed in editions if ed.ocaid and ed.key not in access_by_key]):
        try:
            access_by_key |= get_solr_edition_access(missing)
        except Exception:
            logger.exception("Failed to fetch ebook_access for %s", missing)

    # Only editions Solr can't answer for are asked about here
    availability = lending.get_availability("identifier", [ed.ocaid for ed in editions if ed.ocaid and not access_by_key.get(ed.key)])
    for ed in editions:
        if ed.ocaid and (access := access_by_key.get(ed.key)):
            ed.availability = lending.get_ebook_access_availability(ed.ocaid, EbookAccess.from_solr_str(access))
        else:
            ed.availability = availability.get(ed.ocaid) or {"status": "error"}
    return editions


def follow_redirect(doc):
    if isinstance(doc, str) and doc.startswith("/a/"):
        # Some edition records have authors as ["/a/OL1A""] instead of [{"key": "/a/OL1A"}].
        # Hack to fix it temporarily.
        doc = site.get().get(doc.replace("/a/", "/authors/"))

    if doc and doc.type.key == "/type/redirect":
        key = doc.location
        return site.get().get(key)
    else:
        return doc


def find_references(doc):
    """Yields all references ({"key": ...} dicts) found in the given data.

    Note: infogami's SaveProcessor (infogami/infobase/writequery.py) has a
    similar method for the same purpose. It is instance-bound, so we keep this
    small standalone copy; keep the two in sync when either changes.
    """
    if isinstance(doc, dict):
        if len(doc) == 1 and "key" in doc:
            yield doc["key"]
        else:
            for value in doc.values():
                yield from find_references(value)
    elif isinstance(doc, list):
        for value in doc:
            yield from find_references(value)


class Edition(models.Edition):
    CLASSIFICATION_FIELDS = ("dewey_decimal_class", "lc_classifications")

    @cached_property
    def solr_work_data(self) -> SolrDocument | None:
        import openlibrary.book_providers as bp
        from openlibrary.solr.updater.edition import EditionScorecardForSolr

        work = cast(Work, self.works[0]) if self.works else None
        if work:
            return work._solr_data
        else:
            edition_olid = self.key.split("/")[-1]
            return cast(
                SolrDocument | None,
                get_solr().get(
                    f"/works/{edition_olid}",
                    fields=[
                        *list(WorkSearchScheme.default_fetched_fields),
                        *bp.get_solr_keys(),
                        *list(EditionScorecardForSolr.REQUIRED_SOLR_WORK_FIELDS),
                    ],
                    request_label="GET_WORK_SOLR_DATA",
                ),
            )

    @cached_property
    def solr_last_modified(self) -> datetime | None:
        work = cast(Work, self.works[0]) if self.works else None
        if not work:
            return None

        return work.solr_last_modified

    def is_solr_data_outdated(self) -> bool:
        """
        Returns True if the solr data is outdated compared to the database data.
        """
        if not self.solr_last_modified:
            # Not in solr yet?
            return True

        work = cast(Work, self.works[0]) if self.works else None

        # Stored as a plain int in solr, so need to drop ms
        return self.solr_last_modified < self.last_modified.replace(microsecond=0) or (work.is_solr_data_outdated() if work else False)

    @cached_property
    def scorecard(self):
        from openlibrary.solr.updater.edition import EditionSolrBuilder
        from openlibrary.solr.updater.work import full_ia_metadata_to_lite_metadata

        solr_work = self.solr_work_data

        if not solr_work:
            return None

        edition_solr_builder = EditionSolrBuilder(
            edition=self.dict(),
            solr_work=solr_work,
            db_work=self.works[0].dict() if self.works else None,
            db_authors=[a.dict() for a in self.get_authors()] if self.get_authors() else [],
            # TODO: Switch to using solr instead of IA for metadata
            ia_metadata=full_ia_metadata_to_lite_metadata(self.get_ia_meta_fields()),
        )
        return edition_solr_builder.get_scorecard()

    def get_title(self):
        if self["title_prefix"]:
            return self["title_prefix"] + " " + self["title"]
        else:
            return self["title"]

    def get_title_prefix(self):
        return ""

    # let title be title_prefix + title
    title = property(get_title)
    title_prefix = property(get_title_prefix)

    def get_authors(self):
        """Added to provide same interface for work and edition"""
        work_authors = self.works[0].get_authors() if self.works else []
        authors = [follow_redirect(a) for a in self.authors]
        authors = [a for a in authors if a and a.type.key == "/type/author"]
        return work_authors + authors

    def get_covers(self):
        """
        This methods excludes covers that are -1 or None, which are in the data
        but should not be.
        """
        return [Image(self._site, "b", c) for c in self.covers if c and c > 0]

    def get_cover(self):
        covers = self.get_covers()
        return covers[0] if covers else None

    def get_cover_url(self, size):
        if cover := self.get_cover():
            return cover.url(size)
        elif self.ocaid:
            return self.get_ia_cover(self.ocaid, size)

    def get_cover_aspect_ratio(self) -> float | None:
        if cover := self.get_cover():
            return cover.get_aspect_ratio()
        return None

    def get_ia_cover(self, itemid, size):
        image_sizes = {"S": (116, 58), "M": (180, 360), "L": (500, 500)}
        w, h = image_sizes[size.upper()]
        return f"https://archive.org/download/{itemid}/page/cover_w{w}_h{h}.jpg"

    def get_isbn10(self):
        """Fetches either isbn_10 or isbn_13 from record and returns canonical
        isbn_10
        """
        isbn_10 = self.isbn_10 and canonical(self.isbn_10[0])
        if not isbn_10:
            isbn_13 = self.get_isbn13()
            return isbn_13 and isbn_13_to_isbn_10(isbn_13)
        return isbn_10

    def get_isbn13(self):
        """Fetches either isbn_13 or isbn_10 from record and returns canonical
        isbn_13
        """
        isbn_13 = self.isbn_13 and canonical(self.isbn_13[0])
        if not isbn_13:
            isbn_10 = self.isbn_10 and self.isbn_10[0]
            return isbn_10 and isbn_10_to_isbn_13(isbn_10)
        return isbn_13

    def get_worldcat_url(self):
        url = "https://search.worldcat.org/"
        if self.get("oclc_numbers"):
            return f"{url}/title/{self.oclc_numbers[0]}"
        elif self.get_isbn13():
            # Handles both isbn13 & 10
            return f"{url}/isbn/{self.get_isbn13()}"
        return f"{url}/search?q={self.title}"

    def get_isbnmask(self):
        """Returns a masked (hyphenated) ISBN if possible."""
        isbns = self.get("isbn_13", []) + self.get("isbn_10", [None])
        if isbn := normalize_isbn(isbns[0]):
            try:
                isbn = mask(isbns[0])
            except NotValidISBNError:
                return isbn
        return isbn

    def get_identifiers(self):
        """Returns (name, value) pairs of all available identifiers."""
        names = ["ocaid", "isbn_10", "isbn_13", "lccn", "oclc_numbers"]
        return self._process_identifiers(get_identifier_config("edition").identifiers, names, self.identifiers)

    def get_ia_meta_fields(self):
        # Check for cached value
        # $$$ we haven't assigned _ia_meta_fields the first time around but there's apparently
        #     some magic that lets us check this way (and breaks using hasattr to check if defined)
        if self._ia_meta_fields:
            return self._ia_meta_fields

        if not self.get("ocaid", None):
            meta = {}
        else:
            meta = ia.get_metadata(self.ocaid)
            meta.setdefault("collection", [])

        self._ia_meta_fields = meta
        return self._ia_meta_fields

    def get_available_loans(self):
        """
        Get the resource types currently available to be loaned out for this edition.  Does NOT
        take into account the user's status (e.g. number of books out, in-library status, etc).
        This is like checking if this book is on the shelf.

        Returns [{'resource_id': uuid, 'resource_type': type, 'size': bytes}]

        size may be None"""
        # no ebook
        if not self.ocaid:
            return []

        # already checked out
        if lending.is_loaned_out(self.ocaid):
            return []

        if lending.is_loaned_out_on_ia(self.ocaid):
            return []

        return [{"resource_id": f"bookreader:{self.ocaid}", "resource_type": "bookreader", "size": None}]

    def _process_identifiers(self, config_, names, values):
        id_map = {}
        for id in config_:
            id_map[id.name] = id
            id.setdefault("label", id.name)
            id.setdefault("url_format", None)

        d = MultiDict()

        def process(name, value):
            if value:
                if not isinstance(value, list):
                    value = [value]

                id = id_map.get(name) or web.storage(name=name, label=name, url_format=None)
                for v in value:
                    if v is None:
                        continue

                    d[id.name] = web.storage(
                        name=id.name,
                        label=id.label,
                        value=v,
                        url=id.get("url") and id.url.replace("@@@", v.replace(" ", "")),
                    )

        for name in names:
            process(name, self[name])

        for name in values:
            process(name, values[name])

        return d

    def set_identifiers(self, identifiers):
        """Updates the edition from identifiers specified as (name, value) pairs."""
        names = (
            "isbn_10",
            "isbn_13",
            "lccn",
            "oclc_numbers",
            "ocaid",
        )

        d = {}
        for id in identifiers:
            # ignore bad values
            if "name" not in id or "value" not in id:
                continue
            name, value = id["name"], id["value"]
            if name == "lccn":
                value = normalize_lccn(value)
            # `None` in this field causes errors. See #7999.
            if value is not None:
                d.setdefault(name, []).append(value)

        # clear existing value first
        for name in names:
            self._getdata().pop(name, None)

        self.identifiers = {}

        for name, value in d.items():
            # ocaid is not a list
            if name == "ocaid":
                self.ocaid = value[0]
            elif name in names:
                self[name] = value
            else:
                self.identifiers[name] = value

        if not self.identifiers:
            self.identifiers = None

    def get_classifications(self):
        return self._process_identifiers(
            get_identifier_config("edition").classifications,
            self.CLASSIFICATION_FIELDS,
            self.classifications,
        )

    def set_classifications(self, classifications):
        d = defaultdict(list)
        for c in classifications:
            if "name" not in c or "value" not in c:
                continue
            d[c["name"]].append(c["value"])

        # Clear standalone Edition.CLASSIFICATION_FIELDS
        for name in self.CLASSIFICATION_FIELDS:
            self._getdata().pop(name, None)
        self.classifications = {}

        for name, value in d.items():
            if name in self.CLASSIFICATION_FIELDS:
                self[name] = value
            else:
                self.classifications[name] = value

        if not self.classifications.items():
            self._getdata().pop("classifications", None)

    def get_weight(self):
        """returns weight as a storage object with value and units fields."""
        w = self.weight
        return w and UnitParser(["value"]).parse(w)

    def get_weight_display(self) -> str | None:
        """The weight as stored, with its unit translated, e.g. "270 grams"."""
        return translate_units(self.weight)

    def set_weight(self, w):
        if w:
            self.weight = UnitParser(["value"]).format(w)
        elif (self.get_weight() or {}).get("value"):
            # Only clear a weight the edit form displayed; one it can't parse renders as empty.
            self.weight = None

    def get_physical_dimensions(self):
        d = self.physical_dimensions
        return d and UnitParser(["height", "width", "depth"]).parse(d)

    def get_physical_dimensions_display(self) -> str | None:
        """The dimensions as stored, with their unit translated, e.g. "21 x 14 x 2 centimeters"."""
        return translate_units(self.physical_dimensions)

    def set_physical_dimensions(self, d):
        fields = ["height", "width", "depth"]
        if d:
            self.physical_dimensions = UnitParser(fields).format(d)
        elif any((self.get_physical_dimensions() or {}).get(f) for f in fields):
            # Only clear dimensions the edit form displayed; ones like "24 cm" render as empty.
            self.physical_dimensions = None

    def get_toc_text(self) -> str:
        if toc := self.get_table_of_contents():
            return toc.to_markdown()
        return ""

    def get_table_of_contents(self) -> TableOfContents | None:
        if not self.table_of_contents:
            return None

        return TableOfContents.from_db(self.table_of_contents)

    def set_toc_text(self, text: str | None):
        if text:
            self.table_of_contents = TableOfContents.from_markdown(text).to_db()
        else:
            self.table_of_contents = None

    def get_links(self):
        links1 = [web.storage(url=url, title=title) for url, title in zip(self.uris, self.uri_descriptions)]
        links2 = list(self.links)
        return links1 + links2

    def get_olid(self):
        return self.key.split("/")[-1]

    @property
    def wp_citation_fields(self):
        """
        Builds a Wikipedia book citation as defined by https://en.wikipedia.org/wiki/Template:Cite_book
        """
        citation = {}
        authors = [ar.author for ar in self.works[0].authors]
        if len(authors) == 1:
            citation["author"] = authors[0].name
        else:
            for i, a in enumerate(authors, 1):
                citation[f"author{i}"] = a.name

        citation.update(
            {
                "date": self.get("publish_date"),
                "orig-date": self.works[0].get("first_publish_date"),
                "title": self.title.replace("[", "&#91").replace("]", "&#93"),
                "url": (f"https://archive.org/details/{self.ocaid}" if self.ocaid else None),
                "publication-place": self.get("publish_places", [None])[0],
                "publisher": self.get("publishers", [None])[0],
                "isbn": self.get_isbnmask(),
                "issn": self.get("identifiers", {}).get("issn", [None])[0],
            }
        )

        if self.lccn and (lccn := normalize_lccn(self.lccn[0])):
            citation["lccn"] = lccn
        if self.get("oclc_numbers"):
            citation["oclc"] = self.oclc_numbers[0]
        citation["ol"] = str(self.get_olid())[2:]
        # TODO: add 'ol-access': 'free' if the item is free to read.
        if citation["date"] == citation["orig-date"]:
            citation.pop("orig-date")
        return citation

    def is_fake_record(self):
        """Returns True if this is a record is not a real record from database,
        but created on the fly.

        The /books/ia:foo00bar records are not stored in the database, but
        created at runtime using the data from archive.org metadata API.
        """
        return "/ia:" in self.key

    def set_provider_data(self, data):
        if not self.providers:
            self.providers = []
        self.providers.append(data)

    def set_providers(self, providers):
        from openlibrary.book_providers import is_safe_provider_url

        # Only guards the edit form; a raw `?m=edit` save bypasses this, so the
        # parse-time check in Acquisition.from_json is what protects rendering.
        for provider in providers or []:
            url = provider.get("url")
            if url and not is_safe_provider_url(url):
                raise client.ClientException(
                    "400 Bad Request",
                    f"Invalid provider URL: {url!r}. Must start with http:// or https://.",
                )
        self.providers = providers


class Author(models.Author):
    def get_photos(self):
        return [Image(self._site, "a", id) for id in self.photos if id > 0]

    def get_photo(self):
        photos = self.get_photos()
        return photos[0] if photos else None

    def get_photo_url(self, size):
        photo = self.get_photo()
        return photo and photo.url(size)

    def get_photo_aspect_ratio(self) -> float | None:
        if photo := self.get_photo():
            return photo.get_aspect_ratio()
        return None

    def get_olid(self):
        return self.key.split("/")[-1]

    def get_books(self, q="", sort="editions", page=1, rows=20, mode=""):
        try:
            # safeguard from passing zero/negative offsets to solr
            page = max(1, int(page))
        except ValueError, TypeError:
            page = 1
        return works_by_author(
            self.get_olid(),
            sort=sort,
            page=page,
            rows=rows,
            has_fulltext=mode == "ebooks",
            query=q,
            facet=True,
            request_label="AUTHOR_BOOKS_PAGE",
        )

    def get_readable_book_count(self, q="") -> int:
        """Number of this author's works readable in-browser, for the sublabel on
        the author page's "Readable Only" toggle. One rows=0 count query, scoped
        to the same `q` as the results it labels — the same approach
        _get_readable_count_async takes for /search.
        """
        return works_by_author(
            self.get_olid(),
            rows=0,
            has_fulltext=True,
            query=q,
            facet=False,
            request_label="AUTHOR_BOOKS_READABLE_COUNT",
        ).num_found

    async def get_work_count(self):
        """Returns the number of works by this author."""
        # TODO: avoid duplicate works_by_author calls
        result = await works_by_author_async(self.get_olid(), rows=0, request_label="AUTHOR_WORK_COUNT")
        return result.num_found

    def as_fake_solr_record(self):
        record = {
            "key": self.key,
            "name": self.name,
            "top_subjects": [],
            "work_count": 0,
            "type": "author",
        }
        if self.death_date:
            record["death_date"] = self.death_date
        if self.birth_date:
            record["birth_date"] = self.birth_date
        return record


re_year = re.compile(r"(\d{4})$")


class Work(models.Work):
    def get_olid(self):
        return self.key.split("/")[-1]

    def get_covers(self, use_solr=True) -> list[Image]:
        if self.covers:
            return [Image(self._site, "w", id) for id in self.covers if id > 0]
        elif use_solr:
            return self.get_covers_from_solr()
        else:
            return []

    def get_covers_from_solr(self) -> list[Image]:
        try:
            w = self._solr_data
        except Exception:
            logging.getLogger("openlibrary").exception("Unable to retrieve covers from solr")
            return []
        if w:
            if "cover_id" in w:
                return [Image(self._site, "w", int(w["cover_id"]))]
            elif "cover_edition_key" in w:
                cover_edition = cast(Edition, site.get().get("/books/" + w["cover_edition_key"]))
                cover = cover_edition and cover_edition.get_cover()
                if cover:
                    return [cover]
        return []

    @cached_property
    def _solr_data(self):
        import openlibrary.book_providers as bp
        from openlibrary.solr.updater.edition import EditionScorecardForSolr

        fields = [
            "key",
            "cover_edition_key",
            "edition_key",
            "first_publish_year",
            "has_fulltext",
            "lending_edition_s",
            "public_scan_b",
            "last_modified_i",
            *bp.get_solr_keys(),
            *list(WorkSearchScheme.default_fetched_fields),
            *list(EditionScorecardForSolr.REQUIRED_SOLR_WORK_FIELDS),
        ]
        solr = get_solr()
        return cast(SolrDocument | None, solr.get(self.key, fields=fields, request_label="GET_WORK_SOLR_DATA"))

    @cached_property
    def solr_last_modified(self) -> datetime | None:
        if not self._solr_data:
            return None
        last_modified_i = self._solr_data["last_modified_i"]
        if last_modified_i is None:
            raise ValueError("Work missing last_modified_i solr field")
        return datetime.fromtimestamp(last_modified_i)

    def is_solr_data_outdated(self) -> bool:
        """
        Returns True if the solr data is outdated compared to the database data.

        Note this only checks the current work; it might still be outdated because
        one of the editions has been edited.
        """
        if not self.solr_last_modified:
            # Not in solr yet?
            return True

        # Stored as a plain int in solr, so need to drop ms
        return self.solr_last_modified < self.last_modified.replace(microsecond=0)

    def get_cover(self, use_solr=True):
        covers = self.get_covers(use_solr=use_solr)
        return covers[0] if covers else None

    def get_cover_url(self, size, use_solr=True):
        cover = self.get_cover(use_solr=use_solr)
        return cover and cover.url(size)

    def get_author_names(self, blacklist=None):
        author_names = []
        for author in self.get_authors():
            author_name = author if isinstance(author, str) else author.name
            if not blacklist or author_name.lower() not in blacklist:
                author_names.append(author_name)
        return author_names

    def get_authors(self):
        authors = [a.author for a in self.authors]
        authors = [follow_redirect(a) for a in authors]
        authors = [a for a in authors if a and a.type.key == "/type/author"]
        return authors

    def get_subjects(self):
        """Return subject strings."""
        subjects = self.subjects

        def flip(name):
            if name.count(",") == 1:
                a, b = name.split(",")
                return b.strip() + " " + a.strip()
            return name

        if subjects and not isinstance(subjects[0], str):
            subjects = [flip(s.name) for s in subjects]
        return subjects

    @staticmethod
    def filter_problematic_subjects(subjects, filter_unicode=True):
        def is_ascii(s):
            try:
                return s.isascii()
            except AttributeError:
                return all(ord(c) < 128 for c in s)

        blacklist = [
            "accessible_book",
            "protected_daisy",
            "in_library",
            "overdrive",
            "large_type_books",
            "internet_archive_wishlist",
            "fiction",
            "popular_print_disabled_books",
            "fiction_in_english",
            "open_library_staff_picks",
            "inlibrary",
            "printdisabled",
            "browserlending",
            "biographies",
            "open_syllabus_project",
            "history",
            "long_now_manual_for_civilization",
            "Popular works",
        ]
        blacklist_chars = ["(", ",", "'", ":", "&", "-", "."]
        ok_subjects = []
        for subject in subjects:
            _subject = subject.lower().replace(" ", "_")
            subject = subject.replace("_", " ")
            if (
                _subject not in blacklist
                and (not filter_unicode or (subject.replace(" ", "").isalnum() and is_ascii(subject)))
                and all(char not in subject for char in blacklist_chars)
            ):
                ok_subjects.append(subject)
        return ok_subjects

    def get_related_books_subjects(self, filter_unicode=True):
        return self.filter_problematic_subjects(self.get_subjects(), filter_unicode)

    def get_sorted_editions(
        self,
        ebooks_only: bool = False,
        limit: int | None = None,
        keys: list[str] | None = None,
    ) -> list[Edition]:
        """Get this work's editions sorted by publication year.

        Uses Solr to filter and sort edition keys when the work is indexed,
        then hydrates full Edition records via a single DB get_many lookup,
        falling back to Infogami DB queries if the work is not in Solr or Solr fails.

        :param bool ebooks_only: filter to editions with readable/borrowable ebooks
        :param int | None limit: max editions to return (None returns all up to 10,000)
        :param list[str] keys: ensure specific edition keys are included
        """
        edition_keys: list[str] = []
        ebook_access: dict[str, str | None] = {}
        query_db = False
        try:
            if self._solr_data:  # Confirms the record is in solr
                ebook_access = get_solr_edition_access_for_work(
                    work_key=self.key,
                    ebooks_only=ebooks_only,
                    limit=limit,
                )
                edition_keys = list(ebook_access)
            else:
                query_db = True
        except Exception:
            logger.exception("Failed to fetch Solr edition keys for work %s, falling back to DB", self.key)
            query_db = True

        if query_db:
            edition_keys = self._get_sorted_edition_keys_db(ebooks_only=ebooks_only, limit=limit)

        edition_keys.extend(keys or [])
        return hydrate_editions(edition_keys, ebook_access=ebook_access, query_db=query_db)

    def get_sorted_editions_page(
        self,
        *,
        ebooks_only: bool = False,
        solr_limit: int | None = 10,
        db_limit: int | None = None,
        keys: list[str] | None = None,
    ) -> tuple[list[Edition], int | None]:
        """Get one SSR page of editions plus total Solr hit count when indexed.

        Returns `(editions, num_found)` when served via Solr so the editions table
        can paginate lazily without hydrating every record upfront, or
        `(editions, None)` when falling back to Infogami DB.
        """
        try:
            if self._solr_data:
                result = query_solr_editions_for_work(
                    work_key=self.key,
                    ebooks_only=ebooks_only,
                    limit=solr_limit,
                )
                edition_keys = [*result.keys, *(keys or [])]
                return hydrate_editions(edition_keys, ebook_access=result.ebook_access), result.num_found
        except Exception:
            logger.exception("Failed to fetch paginated Solr edition keys for work %s, falling back to DB", self.key)

        edition_keys = self._get_sorted_edition_keys_db(ebooks_only=ebooks_only, limit=db_limit)
        edition_keys.extend(keys or [])
        return hydrate_editions(edition_keys, query_db=True), None

    def _get_sorted_edition_keys_db(
        self,
        ebooks_only: bool = False,
        limit: int | None = None,
    ) -> list[str]:
        """Legacy Infogami DB fallback for fetching a work's edition keys."""
        db_query = {"type": "/type/edition", "works": self.key}
        db_query["limit"] = limit or 10000  # type: ignore[assignment]

        try:
            solr_data = self._solr_data
        except Exception:
            solr_data = None

        edition_keys: list[str] = []
        if ebooks_only:
            if solr_data:
                from openlibrary.book_providers import get_book_providers

                # Always use solr data whether it's up to date or not
                # to determine which providers this book has
                # We only make additional queries when a
                # trusted book provider identifier is present
                for provider in get_book_providers(solr_data):
                    query = {**db_query, **provider.editions_query}
                    edition_keys += site.get().things(query)
            else:
                db_query["ocaid~"] = "*"

        if not edition_keys:
            solr_is_up_to_date = solr_data and solr_data.get("edition_key") and len(solr_data.get("edition_key")) == self.edition_count
            if solr_is_up_to_date:
                edition_keys += ["/books/" + olid for olid in solr_data.get("edition_key")]
            else:
                # given librarians are probably doing this, show all editions
                edition_keys += site.get().things(db_query)

        return edition_keys

    def has_ebook(self):
        w = self._solr_data or {}
        return w.get("has_fulltext", False)

    first_publish_year = property(lambda self: self._solr_data.get("first_publish_year"))

    def get_edition_covers(self) -> list[tuple[Edition, Image]]:
        """Each edition's cover that the work doesn't have itself, with the edition it came from."""
        editions = site.get().get_many(site.get().things({"type": "/type/edition", "works": self.key, "limit": 1000}))
        seen = {int(c.id) for c in self.get_covers(use_solr=False)}
        found = []
        for edition in editions:
            if (cover := edition.get_cover()) and int(cover.id) not in seen:
                seen.add(int(cover.id))
                found.append((edition, cover))
        return found

    def as_fake_solr_record(self):
        record = {
            "key": self.key,
            "title": self.get("title"),
        }
        if self.subtitle:
            record["subtitle"] = self.subtitle
        return record

    def get_identifiers(self):
        """Returns (name, value) pairs of all available identifiers."""
        names = []
        return self._process_identifiers(get_identifier_config("work").identifiers, names, self.identifiers)

    def set_identifiers(self, identifiers):
        """Updates the work from identifiers specified as (name, value) pairs."""

        d = {}
        if identifiers:
            for id in identifiers:
                if "name" not in id or "value" not in id:
                    continue
                name, value = id["name"], id["value"]
                if value is not None:
                    d.setdefault(name, []).append(value)

        self.identifiers = {}

        for name, value in d.items():
            self.identifiers[name] = value

        if not d.items():
            self.identifiers = None

    def _process_identifiers(self, config_, names, values):
        id_map = {}
        for id in config_:
            id_map[id.name] = id
            id.setdefault("label", id.name)
            id.setdefault("url_format", None)

        d = MultiDict()

        def process(name, value):
            if value:
                if not isinstance(value, list):
                    value = [value]

                id = id_map.get(name) or web.storage(name=name, label=name, url_format=None)
                for v in value:
                    d[id.name] = web.storage(
                        name=id.name,
                        label=id.label,
                        value=v,
                        url=id.get("url") and id.url.replace("@@@", v.replace(" ", "")),
                    )

        for name in names:
            process(name, self[name])

        for name in values:
            process(name, values[name])

        return d


class Subject(client.Thing):
    pass


class SubjectPlace(Subject):
    pass


class SubjectPerson(Subject):
    pass


class User(models.User):
    displayname: str | None

    def get_name(self) -> str:
        return self.displayname or self.key.split("/")[-1]

    name = property(get_name)

    def get_edit_history(self, limit: int = 10, offset: int = 0):
        return site.get().versions({"author": self.key, "limit": limit, "offset": offset})

    def get_users_settings(self):
        return self.preferences()

    def get_edit_count(self) -> int:
        if web.ctx.path.startswith("/admin"):
            return site.get()._request("/count_edits_by_user", data={"key": self.key})
        else:
            return 0

    def get_loan_count(self) -> int:
        return len(lending.get_loans_of_user(self.key))

    def get_loans(self):
        return lending.get_loans_of_user(self.key)

    def get_safe_mode(self):
        return (self.get_users_settings() or {}).get("safe_mode", "").lower()


class UnitParser:
    """Parsers values like dimensions and weight.

    >>> p = UnitParser(["height", "width", "depth"])
    >>> parsed = p.parse("9 x 3 x 2 inches")
    >>> isinstance(parsed, web.utils.Storage)
    True
    >>> sorted(parsed.items())
    [('depth', '2'), ('height', '9'), ('units', 'inches'), ('width', '3')]
    >>> p.format({"height": "9", "width": 3, "depth": 2, "units": "inches"})
    '9 x 3 x 2 inches'
    """

    def __init__(self, fields):
        self.fields = fields

    def format(self, d):
        return " x ".join(str(d.get(k, "")) for k in self.fields) + " " + d.get("units", "")

    def parse(self, s):
        """Parse the string and return storage object with specified fields and units."""
        pattern = "^" + " *x *".join("([0-9.]*)" for f in self.fields) + " *(.*)$"
        rx = re.compile(pattern)
        m = rx.match(s)
        return m and web.storage(zip(self.fields + ["units"], m.groups()))


def translate_units(value: str | None) -> str | None:
    """A stored weight or dimensions value with its unit translated, e.g. "270 grams"."""
    if not value:
        return value
    head, sep, unit = value.rpartition(" ")
    labels = {
        # NOTE: A dimensions unit, shown after the numbers, e.g. "21 x 14 x 2 centimeters".
        "centimeters": _("centimeters"),
        "inches": _("inches"),
        # NOTE: A weight unit, shown after the number, e.g. "270 grams".
        "grams": _("grams"),
        "kilos": _("kilos"),
        "ounces": _("ounces"),
        "pounds": _("pounds"),
    }
    return head + sep + labels.get(unit, unit)


class Changeset(client.Changeset):
    def can_undo(self):
        return False

    def _get_doc(self, key, revision):
        if revision == 0:
            return {"key": key, "type": {"key": "/type/delete"}}
        else:
            d = site.get().get(key, revision).dict()
            return d

    def process_docs_before_undo(self, docs):
        """Hook to process docs before saving for undo.

        This is called by _undo method to allow subclasses to check
        for validity or redirects so that undo doesn't fail.

        The subclasses may overwrite this as required.
        """
        return docs

    def _undo(self):
        """Undo this transaction."""
        docs = [self._get_doc(c["key"], c["revision"] - 1) for c in self.changes]
        docs = self.process_docs_before_undo(docs)

        data = {"parent_changeset": self.id}
        comment = "undo " + self.comment
        return site.get().save_many(docs, action="undo", data=data, comment=comment)

    def get_undo_error(self):
        """Returns a user-facing message if this changeset cannot be undone, or None.

        Undo saves every changed document at (revision - 1) in a single
        save_many call, which infobase validates against the current state of
        every reference. A reference to a record that no longer exists, or that
        has since been merged into another record (a /type/redirect), makes the
        whole save fail. That is what made undoing old author merges return 500
        (see internetarchive/openlibrary#5664). This pre-check detects the
        failure so the UI can explain it instead of showing an error page.
        """
        docs = [self._get_doc(c["key"], c["revision"] - 1) for c in self.changes]
        in_batch = {doc["key"] for doc in docs}

        refs = {ref for doc in docs for ref in find_references(doc) if ref not in in_batch}
        things = {t.key: t for t in site.get().get_many(sorted(refs))}

        for doc in docs:
            for ref in find_references(doc):
                if ref in in_batch:
                    continue
                thing = things.get(ref)
                if thing is None:
                    return _("This merge cannot be undone automatically because %(record)s references %(reference)s, which no longer exists.") % {
                        "record": doc["key"],
                        "reference": ref,
                    }
                thing_type = thing.type.key if hasattr(thing.type, "key") else thing.type
                if thing_type == "/type/redirect":
                    return _(
                        "This merge cannot be undone automatically because %(record)s references %(reference)s, which has since been merged into another record."
                    ) % {"record": doc["key"], "reference": ref}
        return None

    def get_undo_changeset(self):
        """Returns the changeset that undone this transaction if one exists, None otherwise."""
        try:
            return self._undo_changeset
        except AttributeError:
            pass

        changesets = site.get().recentchanges({"kind": "undo", "data": {"parent_changeset": self.id}})
        # return the first undo changeset
        self._undo_changeset = (changesets and changesets[-1]) or None
        return self._undo_changeset


class NewAccountChangeset(Changeset):
    def get_user(self):
        keys = [c.key for c in self.get_changes()]
        user_key = "/people/" + keys[0].split("/")[2]
        return site.get().get(user_key)


class MergeAuthors(Changeset):
    def can_undo(self):
        return self.get_undo_changeset() is None

    def get_master(self):
        master = self.data.get("master")
        return master and site.get().get(master, lazy=True)

    def get_duplicates(self):
        duplicates = self.data.get("duplicates")
        changes = {c["key"]: c["revision"] for c in self.changes}

        return duplicates and [site.get().get(key, revision=changes[key] - 1, lazy=True) for key in duplicates if key in changes]


class MergeWorks(Changeset):
    def can_undo(self):
        return self.get_undo_changeset() is None

    def get_master(self):
        master = self.data.get("master")
        return master and site.get().get(master, lazy=True)

    def get_duplicates(self):
        duplicates = self.data.get("duplicates")
        changes = {c["key"]: c["revision"] for c in self.changes}

        return duplicates and [site.get().get(key, revision=changes[key] - 1, lazy=True) for key in duplicates if key in changes]


class Undo(Changeset):
    def can_undo(self):
        return False

    def get_undo_of(self):
        undo_of = self.data["undo_of"]
        return site.get().get_change(undo_of)

    def get_parent_changeset(self):
        parent = self.data["parent_changeset"]
        return site.get().get_change(parent)


class AddBookChangeset(Changeset):
    def get_work(self):
        book = self.get_edition()
        return (book and book.works and book.works[0]) or None

    def get_edition(self):
        for doc in self.get_changes():
            if doc.key.startswith("/books/"):
                return doc

    def get_author(self):
        for doc in self.get_changes():
            if doc.key.startswith("/authors/"):
                return doc


class Tag(models.Tag):
    """Class to represent /type/tag objects in Open Library."""

    pass


def setup():
    models.register_models()

    client.register_thing_class("/type/edition", Edition)
    client.register_thing_class("/type/author", Author)
    client.register_thing_class("/type/work", Work)

    client.register_thing_class("/type/subject", Subject)
    client.register_thing_class("/type/place", SubjectPlace)
    client.register_thing_class("/type/person", SubjectPerson)
    client.register_thing_class("/type/user", User)
    client.register_thing_class("/type/tag", Tag)

    client.register_changeset_class(None, Changeset)  # set the default class
    client.register_changeset_class("merge-authors", MergeAuthors)
    client.register_changeset_class("merge-works", MergeWorks)
    client.register_changeset_class("undo", Undo)

    client.register_changeset_class("add-book", AddBookChangeset)
    client.register_changeset_class("new-account", NewAccountChangeset)
