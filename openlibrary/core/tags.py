"""Typed tags on a work: the literary form (fiction or nonfiction) and the genres.

A work points at ``/type/tag`` objects (each field holds a list, even where people pick one, as with ``literary_forms``).
Older migrations stored bare keys, so every reader here takes a key string, a ``{"key": ...}`` dict or a Thing.
Anyone who can edit a work can set its tags, with the same spam and captcha checks as any other edit.
"""

import re
import time
from functools import lru_cache

import web

from infogami.utils.view import public
from openlibrary.i18n import gettext as _
from openlibrary.utils import normalize_subject_name
from openlibrary.utils.request_context import site

LITERARY_FORMS = "literary_forms"
GENRES = "genres"
# The work fields that hold tag references, in the order the book page shows them.
WORK_TAG_FIELDS = (LITERARY_FORMS, GENRES, "subgenres")
# Fields where people pick several tags; the others take one.
MANY = frozenset({GENRES, "subgenres"})
# A field's tags by their ``tag_type``. Production typed tags with the plural field name first and is moving to the
# singular (#14229), so both are read; the field name is the one the rest of the code uses.
FIELD_TAG_TYPES = {LITERARY_FORMS: ("literary_form",), GENRES: ("genres", "genre"), "subgenres": ("subgenres", "subgenre")}
# How long a field's tag list is kept in the process before the site is asked again.
TAGS_TTL_SECONDS = 300


def tag_key(value) -> str | None:
    """The tag key behind a stored reference, whichever shape it was saved in."""
    if isinstance(value, str):
        return value or None
    if value is None:
        return None
    return value.get("key") or None


@public
def work_tag_keys(work, fld: str) -> list[str]:
    raw = work.get(fld)
    values = raw if isinstance(raw, list) else [raw]
    return [k for k in (tag_key(v) for v in values) if k]


@lru_cache(maxsize=32)
def _tags_cached(fld: str, _bucket: int) -> tuple[tuple[str, str, str, tuple[str, ...]], ...]:
    """``(key, name, description, slugs)`` for each of the field's tags, by name. ``_bucket`` turns over every ``TAGS_TTL_SECONDS``."""
    keys = [k for tag_type in FIELD_TAG_TYPES.get(fld, (fld,)) for k in site.get().things({"type": "/type/tag", "tag_type": tag_type, "limit": 500})]
    tags = [t for t in site.get().get_many(keys) if t.get("name")]
    return tuple(
        (t.key, t.name, t.get("tag_description") or "", tuple(t.get("slugs") or [normalize_subject_name(t.name)]))
        for t in sorted(tags, key=lambda t: t.name.casefold())
    )


def clear_cache() -> None:
    _tags_cached.cache_clear()


def get_tags_of_type(fld: str) -> list:
    """Every tag a work's ``fld`` may point at, by name. Read from the site at most once per ``TAGS_TTL_SECONDS``: the
    task pool checks thousands of works against the list at a time."""
    return [
        web.storage(key=key, name=name, tag_description=description, slugs=list(slugs))
        for key, name, description, slugs in _tags_cached(fld, int(time.time() // TAGS_TTL_SECONDS))
    ]


# Plural endings, so "Glasses" and "Glass" reach the same stem. Order matters: a sibilant takes
# "es" (glasses, boxes, churches), "ves" is usually a plural of "f" (wolves), "ies" of "y"
# (stories), and anything else takes a plain "s" (thrillers) unless it already ends in s, u or i
# (glass, bus, analysis).
_PLURALS = (
    (re.compile(r"(ss|sh|ch|x|z)es$"), r"\1"),
    (re.compile(r"ves$"), "f"),
    (re.compile(r"ies$"), "y"),
    (re.compile(r"(?<![sui])s$"), ""),
)


# Words ending in "ies" that are not a plural of a "-y" word, so "series" does not become "sery".
# A handful of common ones, rather than a stemmer: the vocabulary is small and these are the ones
# that turn up as subjects and tag names.
_NOT_A_PLURAL = frozenset({"series", "species", "premises", "rabies", "diabetes"})


def _stem(word: str) -> str:
    if word in _NOT_A_PLURAL:
        return word
    for pattern, replacement in _PLURALS:
        if pattern.search(word):
            return pattern.sub(replacement, word)
    return word


def _words(text: str) -> list[str]:
    """A subject or slug as lowercase word stems, so "Horror stories" and "horror_stories" and "Thrillers" all compare plainly."""
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", text.casefold())]


def subject_matches(fld: str, subjects: list[str]) -> dict[str, list[str]]:
    """The field's tags a work's free-text subjects point at: tag key to the subjects that named it, in vocabulary order.

    A tag matches a subject when one of its slugs appears in it as whole words, so "Horror stories" and "Fiction, horror"
    both name Horror and "History" does not name Historical. The slugs are the tag's own, editable on the tag page, so
    a librarian can teach Horror to answer "ghost stories" without a deploy.
    """
    found: dict[str, list[str]] = {}
    for tag in get_tags_of_type(fld):
        phrases = [p for p in (_words(s) for s in tag.slugs) if p]
        for subject in subjects:
            words = _words(subject)
            if any(words[i : i + len(p)] == p for p in phrases for i in range(len(words) - len(p) + 1)):
                found.setdefault(tag.key, []).append(subject)
    return found


def choice_hints(fld: str) -> dict[str, str]:
    """The line under each picker row, by tag name; "" is the "not sure" row.

    Written as examples and gotchas: the vocabulary's definitions only restate the name, so rows without a hint show none.
    """
    if fld == LITERARY_FORMS:
        return {
            "fiction": _("Novels, stories, plays and poems."),
            "nonfiction": _("History, biography, memoir, essays, how-to and reference."),
            "": _("Hard to call, like a book based on a true story or a collection that mixes fiction and nonfiction."),
        }
    return {}


@public
def tag_options(fld: str) -> list[dict]:
    """The field's tags as picker choices: the key submits, the name shows, the hint explains."""
    hints = choice_hints(fld)
    return [web.storage(value=t.key, label=t.name, description=hints.get(t.name.casefold(), "")) for t in get_tags_of_type(fld)]


@public
def tag_choices(fld: str, unsure_label: str, unsure_description: str | None = None, unsure_value: str = "") -> list[dict]:
    """The field's tags as choice-list rows, with "not sure" as a row of its own rather than a way out at the bottom."""
    if unsure_description is None:
        unsure_description = choice_hints(fld).get("", "")
    return [*tag_options(fld), web.storage(value=unsure_value, label=unsure_label, description=unsure_description)]


# How many of a work's subjects a picker reads for suggestions: the first few, which is where the catalog's own go.
SUGGESTION_SUBJECTS = 8


def suggestion_subjects(work) -> list[str]:
    return [str(s) for s in (work.get("subjects") or [])[:SUGGESTION_SUBJECTS]] if work else []


def build_suggestions(hints: dict[str, list[str]] | None) -> dict[str, dict]:
    """A suggested chip's reasons, by tag key: the subjects behind it, and the line the chip shows on hover."""
    return {
        key: {"subjects": subjects, "why": _("Subjects mention %(subjects)s", subjects=", ".join(f"“{s}”" for s in subjects))}
        for key, subjects in (hints or {}).items()
    }


@public
def tag_picker(work, fld: str, selected: list[str] | None = None, suggested: dict[str, list[str]] | None = None) -> dict:
    """A many-tags field as chips (``forms/tag_chips.html.jinja``), for any page that edits the work: every tag of the
    field, the ones picked and the ones its subjects suggest. ``selected`` and ``suggested`` override what the work says."""
    if selected is None:
        selected = work_tag_keys(work, fld) if work else []
    if suggested is None:
        suggested = subject_matches(fld, suggestion_subjects(work))
    options = tag_options(fld)
    # A picked key the vocabulary lacks (retired, renamed away, or mistyped) still gets a chip, so it can be seen and removed.
    if strays := [k for k in dict.fromkeys(selected) if k not in {o["value"] for o in options}]:
        names = {t.key: t.get("name") for t in site.get().get_many(strays)}
        options += [web.storage(value=k, label=names.get(k) or k, description="") for k in strays]
    return {"options": options, "selected": list(selected), "suggested": build_suggestions(suggested)}


def find_tag(fld: str, key: str):
    return next((t for t in get_tags_of_type(fld) if t.key == key), None)


@public
def tag_key_named(fld: str, name: str) -> str | None:
    """The key of the field's tag called ``name``, whatever its case; None when the vocabulary has none."""
    return next((t.key for t in get_tags_of_type(fld) if t.name.casefold() == name.casefold()), None)


def work_tag_names(work, fld: str) -> list[str]:
    """The names of the work's tags in ``fld``, in stored order; a key the vocabulary no longer has is skipped."""
    return [tag.name for k in work_tag_keys(work, fld) if (tag := find_tag(fld, k))]


def literary_form_of(work) -> str:
    """ "fiction", "nonfiction" or "" when the work doesn't say."""
    names = work_tag_names(work, LITERARY_FORMS)
    return names[0].casefold() if names else ""


@public
def is_nonfiction(work) -> bool:
    return literary_form_of(work) == "nonfiction"


@public
def work_tag_summary(work) -> list[str]:
    """The work's literary form, genres and subgenres by name, as the edit form would save them: a nonfiction work's genres are left out."""
    if not work:
        return []
    fields = (LITERARY_FORMS,) if is_nonfiction(work) else WORK_TAG_FIELDS
    return [name for fld in fields for name in work_tag_names(work, fld)]


def work_tags(work) -> list[dict]:
    """The work's tags as the book page shows them, in field order, each linking to its tag page."""
    keys = [k for fld in WORK_TAG_FIELDS for k in work_tag_keys(work, fld)]
    if not keys:
        return []
    tags = {t.key: t for t in site.get().get_many(keys)}
    return [{"name": tag.name, "url": tag.key, "tag_type": tag.get("tag_type") or ""} for k in keys if (tag := tags.get(k)) and tag.get("name")]
