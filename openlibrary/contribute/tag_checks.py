"""A tag check: a task that asks whether a tag already on a work belongs there, where the other tasks fill a blank.

"Yes" changes nothing on the record, so the answer is kept in the store and the task leaves the list. "No" is an edit:
the tag comes off the work, along with the free-text subjects that say the same thing (``save.save_tag_removal``).
"Not sure" counts the way "I couldn't find it" does.

One check exists, for the Dictionary content format. Another is a new ``TagCheck`` in ``CHECKS``, its field guide, and
its own labels for the answers, which the task page spells out for Dictionary (``build_check_choices``).
"""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from openlibrary.core import cache
from openlibrary.core.tags import CONTENT_FORMATS, tag_key_named, work_tag_keys
from openlibrary.i18n import gettext as _
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils.dateutil import MINUTE_SECS
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.contribute.tag_checks")

DICTIONARY = "dictionary"


@dataclass(frozen=True)
class TagCheck:
    # The task's field name, as ``tasks.POINTS`` and the task URLs spell it.
    field: str
    # The work field that holds the tag, and the tag's name in that field's vocabulary.
    tag_field: str
    tag_name: str
    # Where search indexes the tag's key on a work.
    solr_field: str
    # A subject that says the work is one, so it goes when the tag does. LCSH writes the form as a plural
    # ("Law dictionaries", "English language -- Dictionaries"); a singular is usually a title ("Oxford English Dictionary").
    subject: re.Pattern
    # A subject ``subject`` matches that is still right for a book that isn't one.
    keep_subject: re.Pattern
    # An edition title with one of these words says that edition is one, whatever the rest of the work is.
    title_words: tuple[str, ...]


CHECKS = {
    DICTIONARY: TagCheck(
        field=DICTIONARY,
        tag_field=CONTENT_FORMATS,
        tag_name="Dictionary",
        solr_field="content_format_key",
        subject=re.compile(
            r"^\W*(dictionary|dictionnaire|diccionario|dicion[aá]rio|dizionario|w[oö]rterbuch|woordenboek)\W*$"
            r"|\b(dictionaries|dictionnaires|diccionarios|dicion[aá]rios|dizionari|w[oö]rterb[uü]cher|woordenboeken)\b",
            re.IGNORECASE,
        ),
        # "Encyclopedias and dictionaries" is the heading for an encyclopedia; the rest are books about dictionaries.
        keep_subject=re.compile(r"encyclop|enciclop|enzyklop|as topic|history|lexicograph", re.IGNORECASE),
        title_words=("dictionary", "thesaurus", "glossary", "lexicon", "vocabulary", "dictionnaire", "diccionario", "wörterbuch"),
    ),
}


def tag_key(check: TagCheck) -> str | None:
    """The key of the tag the check asks about; None on a site whose vocabulary has no such tag."""
    return tag_key_named(check.tag_field, check.tag_name)


def has_tag(work, check: TagCheck) -> bool:
    # The vocabulary is only read for a work that has some tag in the field, which most don't.
    keys = work_tag_keys(work, check.tag_field)
    return bool(keys) and tag_key(check) in keys


def related_subjects(work, check: TagCheck) -> list[str]:
    """The work's subjects that say what the tag says, in the record's order."""
    subjects = [str(s) for s in work.get("subjects") or []]
    return [s for s in subjects if check.subject.search(s) and not check.keep_subject.search(s)]


def without_tag(doc: dict, check: TagCheck) -> list[str]:
    """Take the tag and its related subjects off ``doc``, a work as a dict, in place. Returns the subjects removed."""
    key = tag_key(check)
    kept = [ref for ref in doc.get(check.tag_field) or [] if (ref if isinstance(ref, str) else ref.get("key")) != key]
    if kept:
        doc[check.tag_field] = kept
    else:
        doc.pop(check.tag_field, None)
    removed = related_subjects(doc, check)
    if removed:
        doc["subjects"] = [s for s in doc["subjects"] if str(s) not in removed]
    return removed


CONFIRMED_TYPE = "contribute-confirmed"
CONFIRMED_TTL = 10 * MINUTE_SECS


def confirmed_cache_key(fld: str) -> str:
    return f"contribute.confirmed:{fld}"


def confirmed_works(fld: str) -> set[str]:
    """The works someone has said "yes" for. Cached, and dropped by each new "yes", so the next page already leaves the book out."""
    mc = cache.get_memcache()
    if (kept := mc.get(confirmed_cache_key(fld))) is None:
        kept = [doc["work"] for doc in site.get().store.values(type=CONFIRMED_TYPE, limit=100_000) if doc.get("field") == fld]
        mc.set(confirmed_cache_key(fld), kept, expires=CONFIRMED_TTL)
    return set(kept)


def confirm(work_key: str, fld: str, user_key: str) -> None:
    """Note that ``user_key`` checked the work and the tag is right. Kept apart from the record: nothing on it changes."""
    store = site.get().store
    key = f"{CONFIRMED_TYPE}-{work_key.rsplit('/', maxsplit=1)[-1]}-{fld}"
    doc = store.get(key) or {"type": CONFIRMED_TYPE, "work": work_key, "field": fld, "people": [], "at": datetime.now(UTC).isoformat(timespec="seconds")}
    if user_key not in doc["people"]:
        doc["people"] = [*doc["people"], user_key]
        store[key] = doc
    cache.get_memcache().delete(confirmed_cache_key(fld))


def is_open(work, fld: str) -> bool:
    """Whether the work still carries the tag and nobody has confirmed it."""
    return has_tag(work, CHECKS[fld]) and work.key not in confirmed_works(fld)


def dewey_classes() -> dict[str, str]:
    """The Dewey main classes by their first digit, in words for someone who has never used a call number."""
    return {
        "0": _("General works and computing"),
        "1": _("Philosophy and psychology"),
        "2": _("Religion"),
        "3": _("Social sciences"),
        "4": _("Language"),
        "5": _("Science"),
        "6": _("Technology and medicine"),
        "7": _("Arts and recreation"),
        "8": _("Literature"),
        "9": _("History and geography"),
    }


def shelf_label(ddc: str) -> str:
    """Where libraries shelve a Dewey number, in words: "Literature", or "Language dictionaries" for 423.

    Dewey marks a dictionary or encyclopedia of a subject with the subdivision 03: 503, 610.3, 340.03, 398.2103. A
    language's own dictionaries have a 3 in the ones place (423, 443). The 800s and 900s number periods the same way
    (813.3, 940.3), so only an unmistakable 03 is read there, and nothing in the 800s.
    """
    if not (m := re.match(r"\s*(\d)(\d)(\d)(?:\.(\d+))?", ddc or "")):
        return ""
    hundreds, tens, ones, decimals = m.groups()
    decimals = decimals or ""
    if hundreds == "4" and ones == "3" and tens != "0":
        return _("Language dictionaries")
    if hundreds == "0" and tens == "3":
        return _("General encyclopedias")
    name = dewey_classes()[hundreds]
    if hundreds == "8":
        return name
    of_the_class = hundreds != "0" and tens == "0" and ones == "3"
    of_a_division = hundreds != "9" and ones == "0" and decimals.startswith("3")
    if of_the_class or of_a_division or decimals.startswith("03") or decimals.endswith("03"):
        return _("%(shelf)s: dictionaries and encyclopedias", shelf=name)
    return name


CLUE_TITLES_SHOWN = 2


def catalog_clues(work_key: str, check: TagCheck) -> dict:
    """What search knows about the work that its own record doesn't say: how many editions it has, how many of them name
    the tag's kind of book in their title, a couple of those titles, and the Dewey number libraries gave it.

    Empty when search can't answer; the task page is whole without it.
    """
    words = " OR ".join(f'"{w}"' for w in check.title_words)
    try:
        result = get_solr().select(
            f'key:"{work_key}"',
            fields=["key", "ddc_sort", "edition_count", "editions:[subquery]"],
            rows=1,
            editions_q="{!terms f=_root_ v=$row.key}",
            editions_fq=f"type:edition AND (title:({words}) OR subtitle:({words}))",
            editions_fl="key,title,subtitle",
            editions_rows=CLUE_TITLES_SHOWN,
            request_label="CONTRIBUTE_TAG_CHECK",
        )
    except Exception:
        logger.exception("Could not read the catalog clues for %s", work_key)
        return {}
    if not result.docs:
        return {}
    doc = result.docs[0]
    editions = doc.get("editions") or {}
    titles = [": ".join(p for p in (e.get("title"), e.get("subtitle")) if p) for e in editions.get("docs") or []]
    return {
        "ddc": doc.get("ddc_sort") or "",
        "editions": doc.get("edition_count") or 0,
        "titled": editions.get("numFound") or 0,
        "titles": [t for t in titles if t],
    }
