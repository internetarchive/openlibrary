"""One field guide per field: the question, where to look it up, and the conventions to follow.

The page links to each source on the edition's ISBN; Open Library fetches nothing from them.
"""

from dataclasses import dataclass
from dataclasses import field as dc_field
from urllib.parse import quote, quote_plus

from markupsafe import Markup

from openlibrary.core.tags import _words
from openlibrary.i18n import gettext as _

HELP_BASE = "https://openlibrary.org/help/faq/editing"
# Open Library's cover guidelines: which image belongs on an edition, and when to replace one.
COVER_GUIDELINES = f"{HELP_BASE}#picture"
# The Library of Congress and OCLC syntax rules Open Library's normalizers implement.
LCCN_SPEC = "https://www.loc.gov/marc/lccn-namespace.html"
OCLC_SPEC = "https://help.oclc.org/Librarian_Toolbox/Searching_WorldCat_Indexes/Bibliographic_records/OCLC_control_number"

# Search pages opened on an ISBN-13, each with the title-and-author search an edition without an ISBN gets instead.
WORLDCAT = "https://search.worldcat.org/search?q=bn:{isbn}"
WORLDCAT_BY_TITLE = "https://search.worldcat.org/search?q={q}"
GOOGLE_BOOKS = "https://books.google.com/books?vid=ISBN{isbn}"
GOOGLE_BOOKS_BY_TITLE = "https://www.google.com/search?tbm=bks&q={q}"
AMAZON = "https://www.amazon.com/s?k={isbn}"
AMAZON_BY_TITLE = "https://www.amazon.com/s?k={q}&i=stripbooks"
LOC = "https://catalog.loc.gov/vwebv/search?searchArg={isbn}&searchCode=GKEY%5E*&searchType=0"
LOC_BY_TITLE = "https://catalog.loc.gov/vwebv/search?searchArg={q}&searchCode=GKEY%5E*&searchType=0"
BETTER_WORLD_BOOKS = "https://www.betterworldbooks.com/product/detail/{isbn}"
BETTER_WORLD_BOOKS_BY_TITLE = "https://www.betterworldbooks.com/search/results?q={q}"
GOODREADS = "https://www.goodreads.com/search?q={isbn}"
GOODREADS_BY_TITLE = "https://www.goodreads.com/search?q={q}"
# The Internet Speculative Fiction Database lists each printing; its title search takes the title alone.
ISFDB = "https://www.isfdb.org/cgi-bin/se.cgi?arg={isbn}&type=ISBN"
ISFDB_BY_TITLE = "https://www.isfdb.org/cgi-bin/se.cgi?arg={title}&type=Fiction+Titles"
# The Library of Congress record an LCCN names, with no search in between.
LOC_RECORD = "https://lccn.loc.gov/{lccn}"
# Genre tags and subjects that mark a work as ISFDB's kind of book, as word stems (see ``tags._words``).
SPECULATIVE_PHRASES = (["science", "fiction"], ["sci", "fi"], ["speculative", "fiction"], ["fantasy"])
# Where a photo of an author that is free to reuse is most likely to be, searched on the author's name.
COMMONS_SEARCH = "https://commons.wikimedia.org/w/index.php?search={q}&title=Special:MediaSearch&type=image"
WIKIPEDIA_SEARCH = "https://en.wikipedia.org/w/index.php?search={q}"
WIKIDATA_ITEM = "https://www.wikidata.org/wiki/{qid}"
# A book's Amazon product id is its ISBN-10; L is the large image. A 1x1 GIF when Amazon has none.
AMAZON_COVER = "https://m.media-amazon.com/images/P/{isbn10}.01.L.jpg"


@dataclass(frozen=True)
class GuidelineNote:
    text: str
    href: str | None = None


@dataclass(frozen=True)
class LookupSource:
    label: str
    url: str  # may hold an {isbn} placeholder
    by_title: str = ""  # the same site searched on {q} (title and author) or {title}, for an edition with no ISBN
    tip: str = ""  # why this source leads, shown under the how-to when the record brings the source in


@dataclass(frozen=True)
class FieldGuide:
    field: str
    label: str
    action: str
    question: str
    how: str  # where to look and what to copy; a blank line starts a new paragraph
    sources: list[LookupSource] = dc_field(default_factory=list)
    why: str = ""
    show_siblings: bool = False  # set only for fields where other editions' values help
    sibling_hint: str = ""
    suggest_from_siblings: bool = False  # offer the other editions' values as one-click answers
    notes: list[GuidelineNote] = dc_field(default_factory=list)
    traps: list[str] = dc_field(default_factory=list)
    placeholder: str = ""
    input_type: str = "text"
    check: str = ""  # what to look at before saving, shown under the answer
    confirm: str = ""  # a checkbox the answer can't be saved without
    choices: str = ""  # a work tag field: the answer is one of its tags, picked rather than typed
    many: bool = False  # choices only: any number of tags, as a row of chips rather than a list of one-pick rows
    not_found: str = ""  # the honest exit's label when it isn't "I couldn't find it"
    quick_next: bool = False  # choices only: clicking the picked row again saves and moves on
    # Sources the record brings in, ahead of the standing ones.
    loc_record: bool = False  # the Library of Congress record, when the edition has an LCCN
    isfdb: bool = False  # ISFDB, when the work is science fiction or fantasy
    scan: str = ""  # what to look for in the Internet Archive scan, when the edition has one; %(link_start)s/%(link_end)s link it
    in_hand: str = ""  # where the answer is printed in a physical copy, shown when there's no scan to point to


def get_field_guides() -> dict[str, FieldGuide]:
    worldcat = LookupSource(_("WorldCat"), WORLDCAT, WORLDCAT_BY_TITLE)
    google = LookupSource(_("Google Books"), GOOGLE_BOOKS, GOOGLE_BOOKS_BY_TITLE)
    amazon = LookupSource(_("Amazon"), AMAZON, AMAZON_BY_TITLE)
    loc = LookupSource(_("Library of Congress"), LOC, LOC_BY_TITLE)
    return {
        "covers": FieldGuide(
            field="covers",
            label=_("Cover"),
            action=_("Add a cover"),
            question=_("Can you find this edition's cover?"),
            how=_(
                "Look the ISBN up on Google Books, Amazon or Better World Books and save the front cover image. "
                "Check that the title, author and publisher on the image match this edition, then upload it here."
            ),
            sources=[google, amazon, LookupSource(_("Better World Books"), BETTER_WORLD_BOOKS, BETTER_WORLD_BOOKS_BY_TITLE)],
            notes=[
                GuidelineNote(
                    _("Upload the cover only, flat and in full: no photos of the book on a table, no 3D mockups, no store badges or watermarks."),
                    COVER_GUIDELINES,
                ),
            ],
            traps=[
                _("Making a cover yourself. If you can't find the real one, leave it for someone who can."),
            ],
            input_type="file",
            check=_("Look for anything that doesn't fit this edition, such as “Graphic Novel”, “Movie tie-in” or a title in another language."),
        ),
        "photos": FieldGuide(
            field="photos",
            label=_("Photo"),
            action=_("Add a photo"),
            question=_("Can you find a photo of this author?"),
            how=_(
                "Search Wikimedia Commons and Wikipedia for the author. Many authors share a name, so check the dates and the books "
                "against this record before you save a photo and upload it here."
            ),
            notes=[
                GuidelineNote(_("Use a photo that is free to share: one from Wikimedia Commons, one in the public domain, or one you took yourself.")),
            ],
            traps=[
                _("A photo of someone else with the same name."),
                _("A press, publisher or news photo. Those are usually under copyright, even when they're easy to find."),
                _("A book cover, a logo or a signature in place of the author."),
            ],
            input_type="file",
            confirm=_("This is this author, and the photo is free to share."),
            not_found=_("I couldn't find one"),
        ),
        "languages": FieldGuide(
            field="languages",
            label=_("Language"),
            action=_("Fill in language"),
            question=_("What language is this edition written in?"),
            how=_(
                "Start with the title, subtitle and publisher on this page. Then look the ISBN up: WorldCat lists the language, "
                "and Google Books shows a “Translated by” line when the edition is a translation."
            ),
            sources=[worldcat, google],
            loc_record=True,
            scan=_("%(link_start)sThe scan%(link_end)s shows the text itself, and a translation names its translator on the title page."),
            in_hand=_("If you have the book, go by the language of the text. A translation names its translator on the title page."),
            show_siblings=True,
            suggest_from_siblings=True,
            sibling_hint=_("Editions of a work usually share a language, but a translation won't. Check this edition's own text."),
            notes=[
                GuidelineNote(
                    _("Record the language of the text, not the language of the title page. A translation is in the language it was translated into."),
                    f"{HELP_BASE}#edit-metadata-language",
                ),
            ],
            placeholder=_("For example English"),
        ),
        "number_of_pages": FieldGuide(
            field="number_of_pages",
            label=_("Page count"),
            action=_("Fill in page count"),
            question=_("How many pages does this edition have?"),
            how=_(
                "Google Books lists the page count as Length. WorldCat has it in the record's description, sometimes only after you sign in. "
                "Amazon's print length often counts every page, so use it to check a number rather than to find one."
            ),
            sources=[google, worldcat, amazon],
            isfdb=True,
            scan=_("%(link_start)sThe scan%(link_end)s has every page. Go to the end of the main text and use the last numbered page."),
            in_hand=_("If you have the book, go to the end of the main text and use the last numbered page."),
            notes=[
                GuidelineNote(
                    _(
                        "Catalogs count front matter differently, so numbers within a few pages of each other are the same count. "
                        "Use the last numbered page of the main text."
                    ),
                    f"{HELP_BASE}#pages",
                ),
            ],
            placeholder=_("For example 320"),
            input_type="number",
        ),
        # A judgment about the work: answer from knowing the book, or look it up.
        "literary_forms": FieldGuide(
            field="literary_forms",
            label=_("Literary form"),
            action=_("Pick fiction or nonfiction"),
            question=_("Is this book fiction or nonfiction?"),
            how=_("Google Books lists Categories such as Fiction / Fantasy, and WorldCat lists Genre headings such as Fiction or Biography."),
            sources=[google, worldcat],
            scan=_("%(link_start)sThe scan%(link_end)s shows the back cover and any jacket flaps, which usually say what kind of book it is."),
            in_hand=_("If you have the book, the back cover and any jacket flaps usually say what kind of book it is."),
            notes=[
                GuidelineNote(_("Nonfiction can read like a story. A memoir that bends the truth is still nonfiction: it is presented as fact.")),
                GuidelineNote(_("Anthologies and collections take the form of what's inside. A book of essays about novels is nonfiction.")),
            ],
            choices="literary_forms",
            not_found=_("Not sure"),
            # An easy call most of the time, so the answer can double as the save.
            quick_next=True,
        ),
        "genres": FieldGuide(
            field="genres",
            label=_("Genres"),
            action=_("Pick genres"),
            question=_("Which genres fit this book?"),
            how=_(
                "Start with the record: the subjects, and the description when there is one. If you know the book, pick from what you know.\n\n"
                "Otherwise look it up. Google Books lists Categories such as Fiction / Horror, WorldCat lists Genre/Form headings such as "
                "Fantasy fiction, and Goodreads shows what readers shelve it as."
            ),
            sources=[google, worldcat, LookupSource(_("Goodreads"), GOODREADS, GOODREADS_BY_TITLE)],
            scan=_("%(link_start)sThe scan%(link_end)s shows the back cover and any jacket flaps, which usually say what kind of book it is."),
            in_hand=_("If you have the book, the back cover and any jacket flaps usually say what kind of book it is."),
            notes=[
                GuidelineNote(
                    _(
                        "Go by what the book is sold as, not every element in it. "
                        "A fantasy with a love story is fantasy; a love story in a fantasy setting is romance."
                    )
                ),
                GuidelineNote(
                    _(
                        "Children's and young adult are audiences, not genres, and a subject of just “Fiction” says nothing about genre. "
                        "With nothing more to go on, choose Not sure."
                    )
                ),
            ],
            choices="genres",
            many=True,
            check=_("Pick every genre that fits. Not sure of one? Leave it out."),
            not_found=_("Not sure"),
        ),
        "publishers": FieldGuide(
            field="publishers",
            label=_("Publisher"),
            action=_("Fill in publisher"),
            question=_("Who published this edition?"),
            how=_(
                "The Library of Congress copies the imprint from the title page, and WorldCat lists it under Publisher. "
                "Google Books often names the parent company instead."
            ),
            sources=[loc, worldcat, google],
            loc_record=True,
            isfdb=True,
            scan=_("%(link_start)sThe scan%(link_end)s shows the title page. Copy the imprint as it's printed there."),
            in_hand=_("If you have the book, copy the imprint as it's printed on the title page or the spine."),
            show_siblings=True,
            notes=[
                GuidelineNote(
                    _("Open Library records the imprint printed on the book, not the parent company. Anchor Books, not Penguin Random House."),
                    f"{HELP_BASE}#publisher",
                ),
            ],
            placeholder=_("Publisher as printed"),
        ),
        "publish_date": FieldGuide(
            field="publish_date",
            label=_("Publish date"),
            action=_("Fill in publish date"),
            question=_("When was this edition published?"),
            how=_("Google Books lists the year as Published, WorldCat as Date, and the Library of Congress record as part of the Published line."),
            sources=[google, worldcat, loc],
            loc_record=True,
            isfdb=True,
            scan=_("%(link_start)sThe scan%(link_end)s shows the copyright page, which gives the year this edition came out."),
            in_hand=_("If you have the book, the copyright page gives the year this edition came out, often next to the publisher."),
            notes=[
                GuidelineNote(
                    _(
                        "Enter the year this edition came out, or the full date if a catalog gives one, such as March 2005. "
                        "A later printing of the same edition keeps the edition's year."
                    )
                ),
            ],
            placeholder=_("For example 2005 or March 2005"),
        ),
        "isbn": FieldGuide(
            field="isbn",
            label=_("ISBN"),
            action=_("Fill in ISBN"),
            question=_("What is this edition's ISBN?"),
            how=_(
                "Search WorldCat or Google Books by title and author, open the record whose publisher, year and format match this one, "
                "and copy the ISBN it lists."
            ),
            sources=[worldcat, google, amazon],
            loc_record=True,
            isfdb=True,
            scan=_("%(link_start)sThe scan%(link_end)s shows the copyright page and the back cover, where the ISBN is printed."),
            in_hand=_("If you have the book, the ISBN is printed on the copyright page and on the back cover, above the barcode."),
            notes=[
                GuidelineNote(
                    _(
                        "An ISBN-10 and an ISBN-13 can name the same edition: 0140449264 and 9780140449266. Paste either, with or without hyphens. "
                        "Books from before 1970 don't have one."
                    )
                ),
            ],
            traps=[
                _("The ISBN belongs to another format of the book: a hardcover, paperback, ebook and audiobook each have their own."),
            ],
            placeholder=_("For example 9780140449266"),
            confirm=_("I checked that the publisher, year and format match this edition."),
        ),
        "lccn": FieldGuide(
            field="lccn",
            label=_("Library of Congress number (LCCN)"),
            action=_("Fill in LCCN"),
            question=_("What is this edition's Library of Congress number?"),
            how=_("Search the Library of Congress catalog for this ISBN, open the matching record and copy the number shown as LCCN."),
            sources=[loc],
            scan=_("%(link_start)sThe scan%(link_end)s shows the copyright page. Books from the 1970s on often print the LCCN there, in the cataloging data."),
            in_hand=_("If you have the book, check the copyright page. Books from the 1970s on often print the LCCN there, in the cataloging data."),
            notes=[
                GuidelineNote(
                    _("Hyphenated and padded forms are the same number: 75-425165 and 75425165. Paste either; Open Library stores the padded form."),
                    LCCN_SPEC,
                ),
            ],
            traps=[
                _("The number belongs to a different edition: another publisher's, a revised edition, a translation or the ebook. Each has its own record."),
            ],
            placeholder=_("For example 75425165"),
            confirm=_("I opened the record and its publisher and edition match this one."),
        ),
        "oclc_numbers": FieldGuide(
            field="oclc_numbers",
            label=_("OCLC/WorldCat number"),
            action=_("Fill in OCLC number"),
            question=_("What is this edition's WorldCat (OCLC) number?"),
            how=_("Search WorldCat for this ISBN, open the matching print record and copy the number shown as OCLC Number."),
            sources=[worldcat],
            notes=[
                GuidelineNote(
                    _("The prefixes ocm, ocn, on and (OCoLC) are padding added by library systems, not part of the number. ocm00047810608 is 47810608."),
                    OCLC_SPEC,
                ),
                GuidelineNote(_("WorldCat sometimes lists one edition more than once. Any of those numbers is right; OCLC merges them over time.")),
            ],
            traps=[
                _("The number belongs to a different record: the ebook, another publisher's edition, a revised edition, large print or a translation."),
                _("Pasting the web address, or leaving the ocm/ocn prefix on."),
            ],
            placeholder=_("Digits only, for example 47810608"),
            confirm=_("I opened a print record and its publisher and edition match this one."),
        ),
    }


def is_speculative(labels: list[str]) -> bool:
    """Whether any of a work's genre names or subjects says science fiction or fantasy."""
    for label in labels:
        words = _words(label)
        if any(words[i : i + len(p)] == p for p in SPECULATIVE_PHRASES for i in range(len(words) - len(p) + 1)):
            return True
    return False


def scan_access(edition) -> str:
    """How far a reader can page through the edition's Internet Archive scan: "public", "borrow", or "" when at most a preview shows."""
    if not edition.get("ocaid"):
        return ""
    if edition.in_borrowable_collection():
        return "borrow"
    if not edition.get_ia_collections() or edition.is_access_restricted() or edition.is_in_private_collection():
        return ""
    return "public"


def scan_tip(field_guide: FieldGuide, scan_url: str, edition) -> Markup:
    """The field's pointer into the edition's scan, with the scan linked, or nothing when the reader can't page through it."""
    # The field check comes first: scan_access asks archive.org.
    if not (field_guide.scan and scan_url and (access := scan_access(edition))):
        return Markup()
    link_start = Markup('<a href="{}" target="_blank" rel="noopener noreferrer" data-ol-link-track="TaskForm|ScanTip">').format(scan_url)
    # Escapes the translated text; only the link markup goes in as is.
    tip = Markup.escape(field_guide.scan) % {"link_start": link_start, "link_end": Markup("</a>")}
    if access == "borrow":
        tip += Markup(" ") + _("You'll need to borrow it first.")
    return tip


def book_tip(field_guide: FieldGuide, scan_url: str, edition) -> Markup:
    """Where the book itself answers the field: its scan when the reader can open one, otherwise a physical copy."""
    return scan_tip(field_guide, scan_url, edition) or Markup.escape(field_guide.in_hand)


def record_sources(field_guide: FieldGuide, lccn: str = "", speculative: bool = False) -> list[LookupSource]:
    """The sources this record brings in, most telling first."""
    out = []
    if field_guide.loc_record and lccn:
        tip = _("This edition has a Library of Congress record, which gives the language and the publisher as printed.")
        out.append(LookupSource(_("Library of Congress record"), LOC_RECORD.format(lccn=quote(lccn)), tip=tip))
    if field_guide.isfdb and speculative:
        tip = _("ISFDB covers science fiction and fantasy printing by printing.")
        out.append(LookupSource(_("ISFDB"), ISFDB, ISFDB_BY_TITLE, tip=tip))
    return out


def build_author_link_outs(name: str, wikidata_id: str = "") -> list[LookupSource]:
    """Where to look for an author's photo, searched on their name. An author linked to Wikidata gets their own item first."""
    q = quote_plus(name)
    out = [LookupSource(_("Wikimedia Commons"), COMMONS_SEARCH.format(q=q)), LookupSource(_("Wikipedia"), WIKIPEDIA_SEARCH.format(q=q))]
    if wikidata_id:
        tip = _("This author is linked to a Wikidata item, which lists their Wikipedia pages and their photos on Wikimedia Commons.")
        out.insert(0, LookupSource(_("Wikidata"), WIKIDATA_ITEM.format(qid=quote(wikidata_id)), tip=tip))
    return out


def build_link_outs(
    field_guide: FieldGuide, isbn13: str | None, title: str = "", authors: str = "", lccn: str = "", speculative: bool = False
) -> list[LookupSource]:
    """The field guide's sources opened on this edition: on its ISBN, or on its title and author when it has none.

    The sources the record brings in come first. A Library of Congress record stands in for the catalog search that would find it.
    """
    extra = record_sources(field_guide, lccn, speculative)
    standing = [s for s in field_guide.sources if not (s.url == LOC and any(e.url.startswith("https://lccn.loc.gov/") for e in extra))]
    out = []
    for s in [*extra, *standing]:
        if "{isbn}" not in s.url:
            url = s.url
        elif isbn13:
            url = s.url.format(isbn=isbn13)
        elif s.by_title and title:
            url = s.by_title.format(q=quote_plus(f"{title} {authors}".strip()), title=quote_plus(title))
        else:
            continue
        out.append(LookupSource(s.label, url, tip=s.tip))
    return out
