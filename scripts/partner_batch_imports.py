"""
Process partner bibliographic csv data into importable json book
records and then batch submit into the ImportBot
`import_item` table (http://openlibrary.org/admin/imports)
which queues items to be imported via the
Open Library JSON import API: https://openlibrary.org/api/import

To Run:

PYTHONPATH=. python ./scripts/partner_batch_imports.py <bibliographic-dir> [--month YYYY-MM] [--ol-config /olsystem/etc/openlibrary.yml]
"""

import datetime as dt
import logging
import os
import re
from collections.abc import Mapping
from typing import cast

import requests

from infogami import config  # noqa: F401 side effects may be needed
from openlibrary.config import load_config
from openlibrary.core.imports import Batch
from openlibrary.plugins.upstream.utils import setup_requests
from openlibrary.utils.job_metrics import JobMetrics
from scripts.solr_builder.solr_builder.fn_to_cli import FnToCLI

logger = logging.getLogger("openlibrary.importer.bwb")

EXCLUDED_AUTHORS = {
    x.casefold()
    for x in (
        "1570 publishing",
        "bad bad girl",
        "bahija",
        "bruna murino",
        "creative elegant edition",
        "delsee notebooks",
        "grace garcia",
        "holo",
        "jeryx publishing",
        "mado",
        "mazzo",
        "mikemix",
        "mitch allison",
        "pickleball publishing",
        "pizzelle passion",
        "punny cuaderno",
        "razal koraya",
        "t. d. publishing",
        "tobias publishing",
    )
}

EXCLUDED_INDEPENDENTLY_PUBLISHED_TITLES = {
    x.casefold()
    for x in (
        # Noisy classic re-prints
        "annotated",
        "annoté",
        "classic",
        "classics",
        "illustarted",  # Some books have typos in their titles!
        "illustrated",
        "Illustrée",
        "original",
        "summary",
        "version",
        # Not a book
        "calendar",
        "diary",
        "journal",
        "logbook",
        "notebook",
        "notizbuch",
        "planner",
        "sketchbook",
    )
}

SCHEMA_URL = "https://raw.githubusercontent.com/internetarchive/openlibrary-client/master/olclient/schemata/import.schema.json"

required_fields: list[str] = []


class Biblio:
    ACTIVE_FIELDS = (
        "title",
        "isbn_13",
        "publish_date",
        "publishers",
        "weight",
        "authors",
        "lc_classifications",
        "number_of_pages",
        "pagination",
        "languages",
        "subjects",
        "source_records",
        "lccn",
        "identifiers",
        "dewey_decimal_class",
    )
    INACTIVE_FIELDS = (
        "copyright",
        "length",
        "width",
        "height",
    )

    NONBOOK = (
        "A2",
        "AA",
        "AB",
        "AJ",
        "AVI",
        "AZ",
        "BK",
        "BM",
        "C3",
        "CD",
        "CE",
        "CF",
        "CR",
        "CRM",
        "CRW",
        "CX",
        "D3",
        "DA",
        "DD",
        "DF",
        "DI",
        "DL",
        "DO",
        "DR",
        "DRM",
        "DRW",
        "DS",
        "DV",
        "EC",
        "FC",
        "FI",
        "FM",
        "FR",
        "FZ",
        "GB",
        "GC",
        "GM",
        "GR",
        "H3",
        "H5",
        "L3",
        "L5",
        "LP",
        "MAC",
        "MC",
        "MF",
        "MG",
        "MH",
        "ML",
        "MS",
        "MSX",
        "MZ",
        "N64",
        "NGA",
        "NGB",
        "NGC",
        "NGE",
        "NT",
        "OR",
        "OS",
        "PC",
        "PP",
        "PRP",
        "PS",
        "PSC",
        "PY",
        "QU",
        "RE",
        "RV",
        "SA",
        "SD",
        "SG",
        "SH",
        "SK",
        "SL",
        "SMD",
        "SN",
        "SO",
        "SO1",
        "SO2",
        "SR",
        "SU",
        "TA",
        "TB",
        "TR",
        "TS",
        "TY",
        "UX",
        "V35",
        "V8",
        "VC",
        "VD",
        "VE",
        "VF",
        "VK",
        "VM",
        "VN",
        "VO",
        "VP",
        "VS",
        "VU",
        "VY",
        "VZ",
        "WA",
        "WC",
        "WI",
        "WL",
        "WM",
        "WP",
        "WT",
        "WX",
        "XL",
        "XZ",
        "ZF",
        "ZZ",
    )

    def __init__(self, data):
        self.REQUIRED_FIELDS = required_fields

        self.primary_format = data[6]
        self.product_type = data[121]
        assert not self.isnonbook(), f"{self.primary_format}/{self.product_type} is NONBOOK"

        self.isbn = data[124]
        self.source_id = f"bwb:{self.isbn}"
        self.isbn_13 = [self.isbn]
        self.title = data[10]
        if self.title.strip() and (prefix := data[11].strip()):
            self.title = f"{prefix} {self.title.lstrip()}"
        self.publish_date = data[20][:4]  # YYYY
        self.publishers = [data[135]]
        self.weight = data[39]
        self.authors = self.contributors(data)
        self.lc_classifications = [data[147]] if data[147] else []
        if data[36] and data[36].isnumeric():
            self.number_of_pages = int(data[36])
            self.pagination = None
        else:
            self.number_of_pages = None
            self.pagination = data[36]
        self.languages = [data[37].lower()]
        self.source_records = [self.source_id]
        self.subjects = [
            s.capitalize().replace("_", ", ")
            for s in data[91:100]
            # + data[101:120]
            # + data[153:158]
            if s
        ]

        self.identifiers = {
            **({"issn": [data[54]]} if data[54] else {}),
            **({"doi": [data[145]]} if data[145] else {}),
        }

        self.lccn = [data[146]] if data[146] else []
        self.dewey_decimal_class = [data[49]] if data[49] else []

        # Inactive fields
        self.copyright = data[19]
        # physical_dimensions
        # e.g. "5.4 x 4.7 x 0.2 inches"
        self.length, self.width, self.height = data[40:43]

        # Assert importable
        for field in self.REQUIRED_FIELDS + ["isbn_13"]:
            assert getattr(self, field), field

    @staticmethod
    def contributors(data):
        def make_author(name, _, typ):
            author = {"name": name}
            if typ == "X":
                # set corporate contributor
                author["entity_type"] = "org"
            # TODO: sort out contributor types
            # AU = author
            # ED = editor
            return author

        contributors = ((data[21 + i * 3], data[22 + i * 3], data[23 + i * 3]) for i in range(5))

        # form list of author dicts
        authors = [make_author(*c) for c in contributors if c[0]]
        return authors

    def isnonbook(self):
        return self.primary_format in self.NONBOOK or "OTH" in self.product_type

    def json(self):
        return {field: getattr(self, field) for field in self.ACTIVE_FIELDS if getattr(self, field)}


def load_state(path, logfile):
    """Retrieves starting point from logfile, if log exists

    Takes as input a path which expands to an ordered candidate list
    of bettworldbks* filenames to process, the location of the
    logfile, and determines which of those files are remaining, as
    well as what our offset is in that file.

    e.g. if we request path containing f1, f2, f3 and our log
    says f2,100 then we start our processing at f2 at the 100th line.

    This assumes the script is being called w/ e.g.:
    /1/var/tmp/imports/2021-08/Bibliographic/*/
    """
    filenames = sorted(os.path.join(path, f) for f in os.listdir(path) if f.startswith("bettworldbks"))
    try:
        with open(logfile) as fin:
            active_fname, offset = next(fin).strip().split(",")
            unfinished_filenames = filenames[filenames.index(active_fname) :]
            return unfinished_filenames, int(offset)
    except ValueError, OSError:
        return filenames, 0


def update_state(logfile, fname, line_num=0):
    """Records the last file we began processing and the current line"""
    with open(logfile, "w") as fout:
        fout.write(f"{fname},{line_num}\n")


def csv_to_ol_json_item(line):
    """converts a line to a book item"""
    try:
        data = line.decode().strip().split("|")
    except UnicodeDecodeError:
        data = line.decode("ISO-8859-1").strip().split("|")

    b = Biblio(data)
    return {"ia_id": b.source_id, "data": b.json()}


def is_low_quality_book(book_item) -> bool:
    """
    Check if a book item is of low quality which means that 1) one of its authors
    (regardless of case) is in the set of excluded authors.
    """
    authors = {a["name"].casefold() for a in book_item.get("authors") or []}
    if authors & EXCLUDED_AUTHORS:  # Leverage Python set intersection for speed.
        return True

    # A recent independently published book with excluded key words in its title
    # (regardless of case) is also considered a low quality book.
    title_words = set(re.split(r"\W+", book_item["title"].casefold()))
    publishers = {p.casefold() for p in book_item.get("publishers") or []}
    publish_year = int(book_item.get("publish_date", "0")[:4])  # YYYY
    return bool("independently published" in publishers and publish_year >= 2018 and title_words & EXCLUDED_INDEPENDENTLY_PUBLISHED_TITLES)


def is_published_in_future_year(book_item: Mapping[str, str | list]) -> bool:
    """
    Prevent import of books with a publication after the current year.

    Some import sources have publication dates in a future year, and the likelihood
    is high that this is bad data. So we don't want to import these.
    """
    publish_year = int(cast(str, book_item.get("publish_date", "0")[:4]))  # YYYY
    this_year = dt.datetime.now().year
    return publish_year > this_year


def queue_items(batch, book_items, metrics: JobMetrics) -> None:
    queued = batch.add_items(book_items)
    metrics.inc("queued", queued)
    metrics.inc("skipped", len(book_items) - queued, reason="already_queued")


def batch_import(path, batch, metrics: JobMetrics, batch_size=5000):
    logfile = os.path.join(path, "import.log")
    filenames, offset = load_state(path, logfile)

    for fname in filenames:
        book_items = []
        with open(fname, "rb") as f:
            logger.info(f"Processing: {fname} from line {offset}")
            for line_num, line in enumerate(f):
                # skip over already processed records
                if offset:
                    if offset > line_num:
                        continue
                    offset = 0

                metrics.inc("lines")
                try:
                    book_item = csv_to_ol_json_item(line)
                    if is_low_quality_book(book_item["data"]):
                        metrics.inc("skipped", reason="low_quality")
                    elif is_published_in_future_year(book_item["data"]):
                        metrics.inc("skipped", reason="future")
                    else:
                        book_items.append(book_item)
                except (AssertionError, IndexError) as e:
                    metrics.inc("skipped", reason="invalid")
                    logger.info(f"Error: {e} from {line!r}")

                # If we have enough items, submit a batch
                if not ((line_num + 1) % batch_size):
                    queue_items(batch, book_items, metrics)
                    update_state(logfile, fname, line_num)
                    book_items = []  # clear added items

            # Add any remaining book_items to batch
            if book_items:
                queue_items(batch, book_items, metrics)
            update_state(logfile, fname, line_num)


def get_batch_name(month: str | None = None, today: dt.date | None = None) -> str:
    """
    :param month: Month of BWB's files, as YYYY-MM
    :param today: Date to work the month out from when month is None
    :return: The month's import batch name, bwb-YYYYMM
    """
    if month:
        date = dt.datetime.strptime(month, "%Y-%m").date()
    else:
        # BWB sends its files around the 15th, so a run in a month's first half is for the month before.
        date = (today or dt.date.today()) - dt.timedelta(days=15)
    return f"bwb-{date:%Y%m}"


def main(batch_path: str, ol_config: str | None = None, month: str | None = None):
    """
    :param batch_path: Folder of bettworldbks* files to queue
    :param ol_config: Path to openlibrary.yml; without it, settings come from OL_* env vars
    :param month: Month of BWB's files, as YYYY-MM, which names the bwb-YYYYMM batch; defaults to the month 15 days ago
    """
    global required_fields

    batch_name = get_batch_name(month)
    load_config(ol_config)
    setup_requests()
    required_fields = requests.get(SCHEMA_URL).json()["required"]

    batch = Batch.find(batch_name) or Batch.new(batch_name)
    with JobMetrics("import-bwb-monthly") as metrics:
        metrics.summary(batch=batch_name)
        batch_import(batch_path, batch, metrics)


if __name__ == "__main__":
    FnToCLI(main).run()
