"""Names and links for the sources of MARC and other source records.

A record id looks like ``marc_loc_2016/BooksAll.2016.part21.utf8:30354813:779``,
``ia:isbn_9781555531799`` or ``amazon:0803226616``. Both the record pages
(``/show-records/...``) and an edition's "Source Records" list show them.
"""

from __future__ import annotations

from dataclasses import dataclass

from markupsafe import Markup

from openlibrary.core.helpers import affiliate_id
from openlibrary.i18n import gettext as _

SOURCE_NAMES = {
    "bpl_marc": "Boston Public Library",
    "CollingswoodLibraryMarcDump10-27-2008": "Collingswood Public Library",
    "harvard_bibliographic_metadata": "Harvard University",
    "hollis_marc": "Harvard's HOLLIS catalog",
    "marc_baclac": "Library and Archives Canada",
    "marc_binghamton_univ": "Binghamton University",
    "marc_bnfrance": "Bibliothèque nationale de France",
    "marc_bnportugal": "Biblioteca Nacional de Portugal",
    "marc_boston_college": "Boston College",
    "marc_columbia": "Columbia University",
    "marc_dnb_202006": "Deutsche Nationalbibliothek",
    "marc_fennica": "Fennica - Finnish National Bibliography",
    "marc_ithaca_college": "Ithaca College Library",
    "marc_laurentian": "The Laurentian Library",
    "marc_loc_2016": "Library of Congress",
    "marc_loc_2019": "Library of Congress",
    "marc_loc_updates": "Library of Congress",
    "marc_marygrove": "Marygrove College",
    "marc_miami_univ_ohio": "Miami University of Ohio",
    "marc_openlibraries_sanfranciscopubliclibrary": "San Francisco Public Library",
    "marc_oregon_summit_records": "Oregon Libraries",
    "marc_overdrive": "OverDrive",
    "marc_records_scriblio_net": "Scriblio",
    "marc_university_of_toronto": "University of Toronto",
    "marc_western_washington_univ": "Western Washington University",
    "talis_openlibrary_contribution": "Talis",
    "unc_catalog_marc": "University of North Carolina",
    "wfm_bk_marc": "Buffalo State College",
}
SOURCE_NAMES |= {f"SanFranPL{i:02d}": "San Francisco Public Library" for i in range(1, 17)}


@dataclass(frozen=True)
class SourceRecord:
    """Where a record came from, and where to read it on Open Library."""

    id: str
    url: str
    source_name: str
    source_url: str


def get_source_record(record_id: str) -> SourceRecord:
    if "/" not in record_id and "_meta.mrc:" in record_id:
        record_id = "ia:" + record_id.split("_", maxsplit=1)[0]
    item = record_id.split("/")[0]
    url = "/show-records/" + record_id

    if item.startswith("ia:"):
        source_name = "Internet Archive"
        source_url = "//archive.org/details/" + item[3:]
    elif item.startswith("promise:"):
        source_name = "Promise Item"
        source_url = "https://archive.org/details/" + item[8:]
    elif item.startswith("amazon:"):
        source_name = "amazon.com"
        source_url = "https://www.amazon.com/?tag=" + affiliate_id("amazon")
    elif item.startswith("bwb:"):
        source_name = "Better World Books"
        source_url = "https://www.betterworldbooks.com/"
    elif item.startswith("google_books:"):
        source_name = "Google Books"
        source_url = "https://books.google.com/"
    elif item.startswith(("idb:", "osp:")):
        source_name = "ISBNdb"
        source_url = "https://isbndb.com/"
    elif item.startswith("openalex:"):
        source_name = "OpenAlex"
        source_url = "https://openalex.org/" + item[9:]
    else:
        source_name = SOURCE_NAMES.get(item, item)
        source_url = "//archive.org/details/" + item
    return SourceRecord(id=record_id, url=url, source_name=source_name, source_url=source_url)


def _link(url: str, label: str, rel: str | None = None) -> Markup:
    if not url:
        return Markup.escape(label)
    if rel:
        # detect-missing-i18n-skip-line
        return Markup('<a href="{}" rel="{}">{}</a>').format(url, rel, label)
    # detect-missing-i18n-skip-line
    return Markup('<a href="{}">{}</a>').format(url, label)


def get_source_html(record_id: str) -> Markup:
    record_type = _("record")
    record_id = record_id.removeprefix("marc:")
    if record_id.startswith("marc"):
        record_type = _("MARC record")
    record = get_source_record(record_id)
    if record.source_name == "Internet Archive":
        record_type = _("item record")
    if record.source_name in ("Promise Item", "ISBNdb", "OpenAlex"):
        return _link(record.source_url, record.source_name)
    return _link(record.source_url, record.source_name) + " " + _link(record.url, record_type, rel="nofollow")
