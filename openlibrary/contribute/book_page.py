"""Tasks on the book page: the fields an edition's own page offers to fill in, each answered in a drawer beside the record.

Only signed-in members are asked, on the edition's own page, in the slot where the value would show. The check for
"missing" and the stop rule are the ones Tasks uses, so a book page never asks for what Tasks would not.
"""

from openlibrary.contribute import initiatives, tasks

# The fields a book page asks for, in the order its summary row shows them. All live on the edition.
FIELDS = ("publish_date", "publishers", "languages", "number_of_pages")
# Where the drawer reads its form and posts its answer: ``URL/OL…M/<field>``.
URL = "/tasks/fill"
# ``data.door`` on a save made here, so the stats can tell it from one made on a Tasks page.
DOOR = "book-page"


def latest(site, key: str):
    """``key`` at its newest revision, read past the cache. A save or undo builds on the whole record, and right after
    the drawer's last save the cache can still hand back the revision before it."""
    if not (newest := site.versions({"key": key, "sort": "-created", "limit": 1})):
        return None
    return site.get(key, revision=newest[0].revision)


def open_fields(edition, site, user_key: str) -> list[str]:
    """The fields to offer ``user_key`` on this edition's page: empty, and neither set aside nor already not found by them."""
    if not (missing := [fld for fld in FIELDS if tasks.is_missing(edition, fld)]):
        return []
    stopped = initiatives.not_found_on(site, edition.key, user_key)
    return [fld for fld in missing if fld not in stopped]


# What happened to each field in one run of the drawer. Skipped fields stay open and keep their "Add".
OUTCOMES = ("saved", "notfound", "filled", "skipped")


def parse_trail(raw: str) -> dict[str, str]:
    """The drawer's ``trail`` (``field.outcome,…``) as a dict, dropping anything that isn't a book-page field and outcome."""
    trail = {}
    for item in (raw or "").split(","):
        fld, _, outcome = item.strip().partition(".")
        if fld in FIELDS and outcome in OUTCOMES:
            trail[fld] = outcome
    return trail


def format_trail(trail: dict[str, str]) -> str:
    return ",".join(f"{fld}.{outcome}" for fld, outcome in trail.items())


def next_field(open_now: list[str], trail: dict[str, str], current: str = "") -> str:
    """The field the drawer moves on to: the first open one, in page order, not already handled or skipped in this run."""
    return next((fld for fld in open_now if fld != current and fld not in trail), "")
