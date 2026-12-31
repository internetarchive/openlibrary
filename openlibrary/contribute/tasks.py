"""A task is derived, never stored: one record, one empty field.

The record is an edition, or for an author field (the photo) an author. A work field (the literary form, the genres) is
still keyed by the edition, so the initiative list and the task URLs stay one shape; its answer saves to the edition's work.
"""

import re
from dataclasses import dataclass

from openlibrary.core.tags import GENRES, LITERARY_FORMS, is_nonfiction, work_tag_keys

# The fields on offer, most valuable first. Four weights match a same-named Edition Scorecard
# check exactly: covers == ``cover`` (35), languages == ``language`` (15), publishers == ``publisher`` (2),
# number_of_pages == ``page_count`` (10). The scorecard has no check specific to lccn or oclc,
# though an OCLC number (like an ISBN) satisfies its ``library_options`` check (score 25, which is
# why oclc_numbers is weighted 25 here); lccn has no scorecard counterpart at all. Kept local
# rather than imported because the scorecard exposes no field -> weight mapping: its checks are
# attributes spread across section classes, under their own names.
# The work tags have no scorecard counterpart either; they sit with the page count as quick, useful answers.
# isbn == ``isbn`` (15); the publish date has no check, and sits with the page count too.
# An author's photo is to their page what a cover is to a book's, so it carries the cover's weight.

POINTS = {
    "covers": 35,
    "photos": 35,
    "lccn": 25,
    "oclc_numbers": 25,
    "isbn": 15,
    "languages": 15,
    "number_of_pages": 10,
    "publish_date": 10,
    LITERARY_FORMS: 10,
    GENRES: 10,
    "publishers": 2,
}
# Fields that live on the work rather than the edition.
WORK_FIELDS = frozenset({LITERARY_FORMS, GENRES})
# Fields that live on an author. A project asks about authors or about books, never both, so its list holds one kind of record.
AUTHOR_FIELDS = frozenset({"photos"})
# Fields answered with an image rather than text.
IMAGE_FIELDS = frozenset({"covers", "photos"})
# The record types a project's list can hold; a merged or deleted record has another type and no task.
RECORD_TYPES = ("/type/edition", "/type/author")
# ISBNs began in 1970; an edition published before then has none to find.
FIRST_ISBN_YEAR = 1970
# A field asked on another field's page when both are open: the form is the lead, the genres follow a "fiction".
COMPANIONS = {LITERARY_FORMS: GENRES}


def is_author(record) -> bool:
    return str(getattr(record, "key", "") or "").startswith("/authors/")


def work_of(edition):
    """The edition's work as a lazy reference, or None for an orphan. An author has none: on one, ``works`` is a lazy back-reference, not a list."""
    if is_author(edition):
        return None
    works = edition.get("works") or []
    return works[0] if works else None


def key_of(olid: str) -> str:
    """The record a task's ID names: ``OL…A`` is an author, ``OL…M`` an edition."""
    return f"/authors/{olid}" if olid.endswith("A") else f"/books/{olid}"


def about_authors(fields) -> bool:
    """Whether a project asking for ``fields`` lists authors rather than books."""
    return bool(fields) and AUTHOR_FIELDS.issuperset(fields)


@dataclass(frozen=True)
class Task:
    olid: str
    field: str

    @property
    def key(self) -> str:
        return f"{self.olid}/{self.field}"


def is_missing(edition, fld: str, work=None) -> bool:
    """``work`` is the edition's work when the caller has it loaded; otherwise it is fetched when a work field asks."""
    # An edition has no ``photos`` key and an author no ``publishers``: empty there isn't a gap.
    if (fld in AUTHOR_FIELDS) != is_author(edition):
        return False
    if fld == "photos":
        return not any(p and p != -1 for p in edition.get("photos") or [])
    if fld == "covers":
        # -1 marks a deleted cover. A scanned book shows its first page as the cover, so it isn't missing one.
        return not edition.get("ocaid") and not any(c and c != -1 for c in edition.get("covers") or [])
    if fld in WORK_FIELDS:
        # An orphan edition has no work to put the answer on, so it has no such task.
        work = work if work is not None else work_of(edition)
        if work is None or work_tag_keys(work, fld):
            return False
        # The genre vocabulary describes fiction, so a nonfiction work has no genre to fill in.
        return not (fld == GENRES and is_nonfiction(work))
    if fld == "number_of_pages" and is_audio(edition):
        return False
    if fld == "isbn":
        # Unlike the other fields, two keys hold it. An edition with no date may be from any year, so it stays a task.
        year = publish_year(edition)
        return not (edition.get("isbn_13") or edition.get("isbn_10")) and not (year and year < FIRST_ISBN_YEAR)
    return edition.get(fld) in (None, "", [])


def publish_year(edition) -> int | None:
    """The latest year in the date, since library records often name an earlier one ("Reprint of 1920 ed., 1998")."""
    years = [int(y) for y in re.findall(r"(?<!\d)\d{4}(?!\d)", str(edition.get("publish_date") or ""))]
    return max(years, default=None)


AUDIO_FORMAT_WORDS = ("audio", "mp3", "cassette", "compact disc")


def is_audio(edition) -> bool:
    """Whether the edition's format names a recording ("Audio CD", "MP3 CD", "Audiobook"), which has no page count."""
    fmt = (edition.get("physical_format") or "").strip().lower()
    return fmt == "cd" or any(word in fmt for word in AUDIO_FORMAT_WORDS)


def tasks_for(record, work=None) -> list[Task]:
    """The fields this edition or author leaves empty, most valuable first."""
    olid = record.key.split("/")[-1]
    return [Task(olid, fld) for fld in POINTS if is_missing(record, fld, work)]


def task_for(record, fld: str) -> Task | None:
    return next((t for t in tasks_for(record) if t.field == fld), None)


def impact(readers: int | None, task: Task) -> int:
    """Readers times the task's points. A book nobody has logged still counts by its task."""
    return max(readers or 0, 1) * POINTS.get(task.field, 0)


def field_values(edition, fld: str) -> list:
    """The edition's values for ``fld`` as a flat list; languages as their codes."""
    if fld == "isbn":
        return [*(edition.get("isbn_13") or []), *(edition.get("isbn_10") or [])]
    raw = edition.get(fld)
    if raw in (None, "", []):
        return []
    if fld == "languages":
        return [lang.key.split("/")[-1] if hasattr(lang, "key") else str(lang).split("/")[-1] for lang in raw]
    return list(raw) if isinstance(raw, list) else [raw]
