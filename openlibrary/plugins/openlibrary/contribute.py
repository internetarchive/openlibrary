"""Open Library Tasks at /tasks: books missing a field, and one page to fill each. A project about authors lists authors instead.

Answers save straight to the record as normal edits, so they show in its history and revert like any other.
Books come from initiatives, fixed lists with their own fields; a request names one with ``initiative=slug``.
"""

import random
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import urlencode

import web

from infogami.utils import delegate
from infogami.utils.view import query_param, render_template
from openlibrary import accounts
from openlibrary.contribute import book_page, feed, initiatives, pitch, save, supply, tasks
from openlibrary.contribute.field_guides import AMAZON_COVER, book_tip, build_author_link_outs, build_link_outs, get_field_guides, is_speculative
from openlibrary.contribute.rows import TaskSummary, dump_book, dump_rows
from openlibrary.contribute.tasks import field_values, work_of
from openlibrary.core import admin, helpers
from openlibrary.core.tags import (
    GENRES,
    LITERARY_FORMS,
    find_tag,
    subject_matches,
    suggestion_subjects,
    tag_choices,
    tag_key_named,
    tag_picker,
    work_tag_names,
)
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.plugins.upstream import spamcheck
from openlibrary.plugins.upstream.utils import markdown_excerpt
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils.request_context import site

LIST_SIZE = 25
# Placeholder cards while a cold cache builds the list in the background; the script swaps them for the rows.
LIST_SKELETON_ROWS = 4
# Rows the public page renders before the feed script takes over.
FEED_SIZE = 12
# Placeholder rows while a cold cache rebuilds the feed pool in the background; the script swaps them for rows as they arrive.
FEED_SKELETON_ROWS = 6
# The "Volunteering @ Open Library" form; applying is how a reader becomes an Open Librarian.
APPLY_FORM_URL = "https://docs.google.com/forms/d/e/1FAIpQLSeU5Y4x6LNl2SW4NktRnZhFUDwhV6l9Xzr-IsqBow1KqNfdYw/viewform"
# The form's "What is your Open Library username?" field, prefilled for signed-in visitors.
APPLY_FORM_USERNAME_FIELD = "entry.629295430"
# Signed-in members see the /tasks intro once. Clicking through sets this cookie, the way banner dismissals do.
INTRO_COOKIE = "tasks_intro"
INTRO_COOKIE_DAYS = 365
# Below this, a count of helpers makes an initiative look empty rather than shared, so the line stays hidden.
MIN_PEOPLE_SHOWN = 5
# The project list keeps this many completed projects, most recently completed first; older ones drop off.
COMPLETED_SHOWN = 5


def setup():
    pass


def get_filters() -> dict[str, tuple[str, tuple[str, ...]]]:
    """The rail's filters by ``task`` query value: a label and the fields it covers."""
    return {
        "covers": (_("Cover"), ("covers",)),
        "photos": (_("Photo"), ("photos",)),
        "languages": (_("Language"), ("languages",)),
        "number_of_pages": (_("Page count"), ("number_of_pages",)),
        "publishers": (_("Publisher"), ("publishers",)),
        "publish_date": (_("Publish date"), ("publish_date",)),
        "isbn": (_("ISBN"), ("isbn",)),
        "identifiers": (_("Identifiers"), ("lccn", "oclc_numbers")),
        LITERARY_FORMS: (_("Fiction or nonfiction"), (LITERARY_FORMS,)),
        GENRES: (_("Genre"), (GENRES,)),
    }


def get_filter_headings() -> dict[str, str]:
    """The dashboard's heading per filter: a whole phrase, so each language can case and order it."""
    return {
        "covers": _("Books missing a cover"),
        "photos": _("Authors missing a photo"),
        "languages": _("Books missing a language"),
        "number_of_pages": _("Books missing a page count"),
        "publishers": _("Books missing a publisher"),
        "publish_date": _("Books missing a publish date"),
        "isbn": _("Books missing an ISBN"),
        "identifiers": _("Books missing identifiers"),
        LITERARY_FORMS: _("Books not marked fiction or nonfiction"),
        GENRES: _("Books missing a genre"),
    }


def visible_filters(fields: tuple[str, ...]) -> dict[str, tuple[str, tuple[str, ...]]]:
    return {fid: f for fid, f in get_filters().items() if set(f[1]) <= set(fields)}


def normalize_filter(raw: str, fields: tuple[str, ...] = tuple(tasks.POINTS)) -> str:
    """A known filter or "". Every filter works by URL; which ones the rail links is the initiative's call."""
    return raw if raw in visible_filters(fields) else ""


def get_initiative(slug: str) -> initiatives.Initiative:
    """The initiative a request names, or the headline one."""
    return initiatives.get(slug) or initiatives.headline()


def get_task_initiative(slug: str, edition_key: str, fld: str) -> initiatives.Initiative:
    """The initiative a task page works in: the one its URL names (hidden too, as the save honors it), else the headline,
    unless only another project lists the book, so a bare link from elsewhere keeps "Skip" and "Save and next" in that project."""
    if found := initiatives.get(slug, hidden=True):
        return found
    lead = initiatives.headline()
    return initiatives.containing(edition_key, fld, lead) or lead


def initiative_param(initiative: initiatives.Initiative) -> str:
    """What URLs carry for the initiative: nothing for the headline one, so its links stay as they were."""
    return "" if initiative.slug == initiatives.headline().slug else initiative.slug


def build_edit_saved(payload: str) -> pitch.EditSaved:
    """The thank-you banner an edit-page save lands on, naming the project in the save's flash message. Does no I/O: the site shell builds it."""
    if not (named := pitch.decode(payload)):
        return pitch.EditSaved()
    initiative, left = named
    project = pitch.Project(
        slug=initiative.slug,
        title=initiatives.describe(initiative)["title"],
        url=build_dashboard_url(initiative=initiative_param(initiative)),
        # No-break spaces: in a chip that wraps on a phone, the count stays in one piece.
        left=ungettext("%(count)s task left", "%(count)s tasks left", left, count=helpers.commify(left)).replace(" ", "\N{NO-BREAK SPACE}") if left else "",
    )
    return pitch.EditSaved(project=project, dismiss_cookie=pitch.dismiss_cookie())


def render_contribute(template: str, title: str, **params):
    return render_template("contribute", web.storage(template=template, title=title, params=params))


def require_login(path: str):
    """The signed-in user; visitors are sent to log in and brought back to ``path``."""
    if not (user := accounts.get_current_user()):
        raise web.seeother(f"/account/login?{urlencode({'redirect': path})}")
    return user


def build_dashboard_url(task: str = "", base: str = "/tasks", initiative: str = "") -> str:
    query = urlencode({k: v for k, v in {"initiative": initiative, "task": task}.items() if v})
    return f"{base}?{query}" if query else base


def build_next_url(back: str, after: tasks.Task, saved: bool, initiative: str = "", surprise: bool = False, picked: str = "") -> str:
    """Another random task from the same initiative, filter and field, skipping the book just done; ``saved`` carries the receipt along.

    ``surprise`` means "Surprise me" chose the field rather than the user, so the next pick is open again.
    ``picked`` is the tags a work answer saved (see ``picked_param``).
    """
    params = {"initiative": initiative, "task": back, "field": "" if surprise else after.field, "exclude": after.olid}
    params |= {"saved": after.key, "picked": picked} if saved else {}
    return f"/tasks/one?{urlencode({k: v for k, v in params.items() if v})}"


def get_language_names(codes: set[str]) -> dict[str, str]:
    names = {}
    for code in codes:
        if lang := site.get().get(f"/languages/{code}"):
            names[code] = lang.name or code
    return names


def build_sibling_rows(fld: str, others: list, limit: int = 10) -> list[dict]:
    """One line per other edition: its value for this field, plus enough to tell the editions apart. Filled ones first."""
    values = {e.key: field_values(e, fld) for e in others}
    names = get_language_names({str(v) for vs in values.values() for v in vs}) if fld == "languages" else {}
    rows = []
    for e in sorted(others, key=lambda e: not values[e.key])[:limit]:
        year = e.get_publish_year()
        about = [
            ", ".join(e.get("publishers") or []) if fld != "publishers" else "",
            str(year) if year else "",
            e.get("physical_format") or "",
        ]
        rows.append({"url": e.key, "value": ", ".join(names.get(str(v), str(v)) for v in values[e.key]), "about": ", ".join(p for p in about if p)})
    return rows


def format_field_value(edition, fld: str) -> str:
    """The field's current value as the receipt shows it. A cover or photo is shown as the image instead."""
    if fld in tasks.IMAGE_FIELDS:
        return ""
    if fld in tasks.WORK_FIELDS:
        work = work_of(edition)
        return ", ".join(work_tag_names(work, fld)) if work else ""
    values = field_values(edition, fld)
    if fld == "languages":
        names = get_language_names({str(v) for v in values})
        return ", ".join(names.get(str(v), str(v)) for v in values)
    return ", ".join(str(v) for v in values)


def picked_param(answers: dict[str, list[str]]) -> str:
    """A work answer's tags for the next page's receipt, as ``OL1T,OL2T``. The receipt can't read them back off the
    work: the next request may still get the copy cached from before the save."""
    return ",".join(dict.fromkeys(k.strip().removeprefix("/tags/") for keys in answers.values() for k in keys if k.strip()))


def format_picked(picked: str) -> tuple[list[str], str]:
    """The fields ``picked`` filled and their tag names, as "Fiction · Mystery, Thriller"; unknown tags are dropped."""
    keys = [f"/tags/{k}" for k in picked.split(",") if k]
    names = {f: [tag.name for k in keys if (tag := find_tag(f, k))] for f in (LITERARY_FORMS, GENRES)}
    fields = [f for f, n in names.items() if n]
    return fields, " · ".join(", ".join(names[f]) for f in fields)


def describe_saved(edition, fld: str, picked: str = "") -> tuple[str, str]:
    """The receipt's field label and value: the picked tags when a work answer passed them on, else the record's value."""
    fields, value = format_picked(picked)
    if fields:
        return answers_label(fields), value
    return get_field_guides()[fld].label, format_field_value(edition, fld)


CONTRIBUTORS_SHOWN = 6


def format_contributors(edition) -> str:
    """The edition's contributors with their roles, as "Ken Liu (Translator), Stephan Martiniere (Cover artist)".

    A translator, narrator or illustrator says what kind of edition this is. Older records keep them as plain strings.
    """
    out = []
    for c in edition.get("contributors") or []:
        name, role = str(c.get("name") or "").strip(), str(c.get("role") or "").strip()
        if name:
            out.append(f"{name} ({role})" if role else name)
    out += [text for c in edition.get("contributions") or [] if (text := str(c).strip())]
    return ", ".join(list(dict.fromkeys(out))[:CONTRIBUTORS_SHOWN])


def build_edition_field_rows(edition, fld: str) -> list[dict]:
    """The edition's record as the task page shows it: the fields it has, plus the one being asked about, in place."""
    rows = [
        ("publishers", _("Publisher")),
        ("publish_date", _("Published")),
        ("physical_format", _("Format")),
        ("contributors", _("Contributors")),
        ("number_of_pages", _("Pages")),
        ("languages", _("Language")),
        ("isbn", _("ISBN")),
        ("lccn", _("LCCN")),
        ("oclc_numbers", _("OCLC")),
        # Last, so the publisher, year and ISBN to check the images against are read first.
        ("covers", _("Cover")),
    ]
    out = []
    for f, label in rows:
        if f == "isbn":
            value = edition.get_isbn13() or ", ".join(edition.get("isbn_10") or [])
        elif f == "contributors":
            value = format_contributors(edition)
        else:
            value = format_field_value(edition, f)
        if value or f == fld:
            out.append({"label": label, "value": value, "ask": f == fld})
    return out


def text_of(block) -> str:
    """A description's text, whether stored as a string or a ``/type/text`` block."""
    return str(getattr(block, "value", block) or "")


def genre_labels(edition) -> list[str]:
    """What the work says about its genre in words: its genre tags' names, then all of its subjects."""
    if not (work := work_of(edition)):
        return []
    return [*work_tag_names(work, GENRES), *(str(s) for s in work.get("subjects") or [])]


def genre_hints(edition) -> dict[str, list[str]]:
    """Genre tag key to the work's subjects that name it. The subjects are the record's strongest clue to its genres,
    so the page sets those chips in a row of their own and, on hover, points back at the subjects; it never picks for the reader."""
    return subject_matches(GENRES, suggestion_subjects(work_of(edition)))


def build_work_field_rows(edition, fld: str, hits: Sequence[str] = ()) -> list[dict]:
    """The work's record as a work-level task shows it: what the whole work says, with the blank in place.

    The other work tags show too, so a genre task sees the book is fiction and a form task sees the genres someone already picked.
    ``hits`` are the subjects behind a suggested genre; the Subjects row carries them as ``parts`` so a hovered chip can light its own.
    """
    work = work_of(edition)
    subjects = suggestion_subjects(work)
    field_guides = get_field_guides()
    rows = [
        (_("First published"), work.get("first_publish_date") if work else ""),
        (_("Subjects"), ", ".join(subjects)),
        (_("Editions"), str(edition.works[0].get_edition_count()) if edition.works else ""),
    ]
    rows += [(field_guides[f].label, format_field_value(edition, f)) for f in tasks.WORK_FIELDS if f != fld and f in field_guides]
    out = [{"label": label, "value": value, "ask": False} for label, value in rows if value]
    for row in out:
        if row["label"] == _("Subjects") and hits:
            row["parts"] = [{"text": s, "hit": s in hits} for s in subjects]
    out.append({"label": field_guides[fld].label, "value": "", "ask": True})
    return out


# The choice-list row that is an honest exit rather than an answer.
UNSURE = "unsure"


def is_choice_list(fld: str) -> bool:
    """Whether the field's answer is one row of a choice list, where "Not sure" is a row too."""
    guide = get_field_guides()[fld]
    return bool(guide.choices) and not guide.many


def build_choices(field_guide, reveals: str = "") -> list:
    """A choice field's rows: the field's tags, then "Not sure". ``reveals`` marks the "Fiction" row as the one that opens the companion."""
    if not field_guide.choices or field_guide.many:
        return []
    rows = tag_choices(field_guide.choices, field_guide.not_found or _("Not sure"), unsure_value=UNSURE)
    if reveals and (fiction := tag_key_named(field_guide.choices, "fiction")):
        for row in rows:
            if row.value == fiction:
                row.reveals = reveals
    return rows


def build_many(field_guide, selected: Sequence[str], suggested: dict[str, list[str]] | None = None) -> dict | None:
    """A many-tags field's chips: every tag of the field, with the ones already picked marked.

    ``suggested`` maps a tag key to the subjects that name it; those chips sit in a row of their own above the rest."""
    if not field_guide.many:
        return None
    return tag_picker(None, field_guide.choices, selected=list(selected), suggested=suggested or {})


def build_companion(edition, fld: str, selected: Sequence[str], suggested: dict[str, list[str]] | None = None) -> dict | None:
    """The field asked alongside ``fld`` when the book is open for both: on the literary form page, the genres once "Fiction" is picked."""
    if not (other := tasks.COMPANIONS.get(fld)) or not tasks.task_for(edition, other):
        return None
    guide = get_field_guides()[other]
    return {
        "field": other,
        "label": guide.label,
        "hint": guide.check,
        **tag_picker(None, other, selected=list(selected), suggested=suggested or {}),
    }


def build_evidence(edition) -> str:
    """What the record itself says, for a task that is a judgment rather than a lookup: the blurb, as plain text."""
    work = work_of(edition)
    blurb = (text_of(work.get("description")) if work else "") or text_of(edition.get("description"))
    return markdown_excerpt(blurb, max_length=600)


def build_scope(fld: str, edition_line: str) -> str:
    """What an answer covers, for under the question: this one edition, named when the record can name it, or the whole work."""
    if fld in tasks.AUTHOR_FIELDS:
        return _("The photo shows on this author's page and beside their books.")
    if fld in tasks.WORK_FIELDS:
        return _("Your answer applies to every edition of this book, not just this one.")
    if edition_line:
        return _("Answer for this edition only: %(edition)s. Other editions of the book can differ.", edition=edition_line)
    return _("Answer for this edition only. Other editions of the book can differ.")


def count_sibling_values(fld: str, others: list, limit: int = 5) -> dict:
    """How often each value appears across the other editions, most common first."""
    values = [field_values(e, fld) for e in others]
    counts = Counter(str(v) for vs in values for v in vs)
    names = get_language_names(set(counts)) if fld == "languages" else {}
    total = len(others) or 1
    common = counts.most_common()
    return {
        "values": [{"value": v, "label": names.get(v, v), "count": n, "share": round(100 * n / total)} for v, n in common[:limit]],
        "more": len(common) - limit if len(common) > limit else 0,
        "unfilled": sum(1 for vs in values if not vs),
    }


def build_book_header(edition, readers: int | None = None) -> dict:
    """What the book header shows. Live from the local record.

    Missing fields come back from the models as infogami's Nothing, which can't be serialized to JSON, hence the ``or``s.
    """
    work = edition.works[0] if edition.works else None
    year = edition.get_publish_year()
    edition_line_parts = [p for p in [", ".join(edition.get("publishers") or []), str(year) if year else "", edition.get("physical_format") or ""] if p]
    seen: set[str] = set()
    author_names = []
    for a in edition.get_authors():
        if a and a.get("name") and a.key not in seen:
            seen.add(a.key)
            author_names.append(a.name)
    return {
        "kind": "book",
        "key": edition.key,
        "olid": edition.key.split("/")[-1],
        "edit_url": edition.url(suffix="/edit"),
        "title": edition.get_title() or "",
        "authors": ", ".join(author_names),
        "cover_url": edition.get_cover_url("M") or None,
        # The Internet Archive scan, where the title and copyright pages answer most questions.
        "scan_url": f"https://archive.org/details/{ocaid}" if (ocaid := edition.get("ocaid")) else "",
        "edition_line": " · ".join(edition_line_parts),
        "isbn13": edition.get_isbn13() or None,
        "edition_count": (work.get_edition_count() or 1) if work else 1,
        "work_key": work.key if work else None,
        "readers": readers,
    }


def format_life(author) -> str:
    """An author's dates as the record gives them: "1903 - 1950" as their page writes it, or the one it has."""
    born, died = str(author.get("birth_date") or "").strip(), str(author.get("death_date") or "").strip()
    if born and died:
        return _("%(born)s - %(died)s", born=born, died=died)
    return _("Born %(date)s", date=born) if born else _("Died %(date)s", date=died) if died else ""


def build_author_header(author, readers: int | None = None) -> dict:
    """An author in the shape of ``build_book_header``, so the same card and page show either: the name as the title,
    their dates as the byline, the photo as the cover."""
    return {
        "kind": "author",
        "key": author.key,
        "olid": author.key.split("/")[-1],
        "edit_url": author.url(suffix="/edit"),
        "title": author.get("name") or "",
        "authors": format_life(author),
        "cover_url": author.get_photo_url("M") or None,
        "scan_url": "",
        "edition_line": "",
        "isbn13": None,
        "edition_count": None,
        "work_key": None,
        "readers": readers,
    }


def build_header(record, readers: int | None = None) -> dict:
    return build_author_header(record, readers) if tasks.is_author(record) else build_book_header(record, readers)


def record_image_url(record) -> str:
    """The record's own image: an author's photo, an edition's cover."""
    return (record.get_photo_url("M") if tasks.is_author(record) else record.get_cover_url("M")) or ""


def build_task_url(task: tasks.Task, back: str = "", initiative: str = "", surprise: bool = False) -> str:
    url = f"/tasks/task/{task.olid}/{task.field}"
    params = {"back": back, "initiative": initiative, "surprise": "1" if surprise else ""}
    return f"{url}?{query}" if (query := urlencode({k: v for k, v in params.items() if v})) else url


def build_task_summary(task: tasks.Task, field_guides, back: str = "", initiative: str = "") -> dict:
    field_guide = field_guides[task.field]
    return {
        "key": task.key,
        "field": task.field,
        "label": field_guide.label,
        "action_label": field_guide.action,
        "url": build_task_url(task, back, initiative),
    }


def get_filter_fields(task: str, initiative: initiatives.Initiative) -> tuple[str, ...]:
    """The filter's fields, or with no filter, the initiative's own."""
    return get_filters()[task][1] if task else initiative.fields


def build_task_rows(task: str, initiative: initiatives.Initiative, fields: tuple[str, ...] | None = None) -> list[dict] | None:
    """A random draw of the filter's books from the initiative, each with its open tasks weighted by ``tasks.impact`` for "Surprise me".

    No filter means the initiative's own fields; ``fields`` narrows the draw within the filter.
    None while the initiative's gaps are still being built.
    """
    fields = fields or get_filter_fields(task, initiative)
    if (candidates := supply.candidates(initiative, fields)) is None:
        return None
    field_guides = get_field_guides()
    slug = initiative_param(initiative)
    rows: list[dict] = []
    for cand in candidates:
        if len(rows) == LIST_SIZE:
            break
        # The shared gaps can lag the database; a field filled since the last rebuild is no longer a task.
        if ts := [t for t in tasks.tasks_for(cand.edition) if t.field in fields and t.field not in cand.not_found]:
            rows.append(
                {
                    "book": build_header(cand.edition, cand.readers),
                    "tasks": [build_task_summary(t, field_guides, task, slug) | {"weight": tasks.impact(cand.readers, t)} for t in ts],
                }
            )
    return rows


def get_initiative_people(initiative: initiatives.Initiative) -> int | None:
    """How many people have saved for ``initiative``, from the stats job's latest counts; None until it has counted.
    Yesterday's doc covers just after midnight."""
    for doc in reversed(admin.get_count_docs(2)):
        if (people := admin.initiative_counts(doc).get(initiative.slug, {}).get("people")) is not None:
            return people
    return None


def build_initiative_cards(current: initiatives.Initiative) -> list[dict]:
    """One entry per initiative in the dashboard's project list, all one shape; only the open one is selected.

    Asking for every initiative's gaps starts the builds for all of them, so the first visit warms the lot.
    The percent takes dozens of saves to move a point, so each card also counts the tasks left, which moves on every
    save, and from MIN_PEOPLE_SHOWN up, how many people have saved for it.
    """
    cards = []
    listed = initiatives.listed()
    # With nothing listed, the headline falls back to one that isn't; it still gets a card, so the page has a project to show.
    if all(i.slug != current.slug for i in listed):
        listed.append(current)
    for initiative in listed:
        gaps = initiatives.get_gaps(initiative)
        p = initiatives.progress(gaps, initiative.fields, initiative.start, initiative.goal) if gaps else None
        counted = get_initiative_people(initiative) if p else None
        people = counted or 0
        finished = initiative.status() == "ended"
        reached = bool(initiative.reached_at or (p and p["reached"]))
        reached_on = helpers.format_date(initiative.reached_at, format="medium") if initiative.reached_at else ""
        cards.append(
            initiatives.describe(initiative)
            | {
                "slug": initiative.slug,
                "on": initiative.slug == current.slug,
                "url": build_dashboard_url(initiative=initiative_param(initiative)),
                # None while the list is still being built.
                "percent": p["percent"] if p else None,
                "figure": _("%(percent)s%%", percent=p["percent"]) if p else "",
                "done_label": (
                    (
                        _("%(percent)s%% done, goal reached", percent=p["percent"])
                        if reached
                        # The goal goes in already formatted ("90%"), through the "%(percent)s%%" string the
                        # figure uses, so this string has one %% and each language places its own % sign.
                        # Weblate counts a second %% as an unnamed placeholder and flags the string.
                        else _("%(percent)s%% done, goal %(goal)s", percent=p["percent"], goal=_("%(percent)s%%", percent=p["goal"]))
                    )
                    if p
                    else ""
                ),
                # The goal is where the project counts as a success; the ring keeps filling past it.
                "goal": initiative.goal,
                # Where the ring's goal mark sits, in degrees from twelve o'clock: 3.6 a percent.
                "goal_angle": round(initiative.goal * 3.6, 1),
                "reached": reached,
                "goal_label": _("Goal reached") if reached else _("Goal: %(percent)s%%", percent=initiative.goal),
                # The project list's line for one past its goal, running or ended; the date shows once ``record_reached`` has kept it.
                "reached_label": _("Goal reached · %(date)s", date=reached_on) if reached_on else _("Goal reached"),
                # Out of the tasks open at the start, the same count the percent is taken from.
                "tasks_done": (
                    ungettext(
                        "%(done)s of %(count)s task done",
                        "%(done)s of %(count)s tasks done",
                        p["start"],
                        done=helpers.commify(max(0, p["start"] - p["open"])),
                        count=helpers.commify(p["start"]),
                    )
                    if p
                    else ""
                ),
                "tasks_left": ungettext("%(count)s task left", "%(count)s tasks left", p["open"], count=helpers.commify(p["open"])) if p else "",
                # An ended one hands out no tasks, so its row says how it finished instead of what is left.
                "finished": finished,
                "finished_label": (
                    _("Finished · goal reached") if reached else _("Finished · %(percent)s%% filled", percent=p["percent"]) if p else _("Finished")
                ),
                # Finished, or past its goal: listed apart from the projects still asking for help.
                "completed": finished or reached,
                # Reached but not yet kept by ``record_reached`` means it got there just now.
                "completed_at": (initiative.reached_at or initiative.ends_at or datetime.now(UTC)) if finished or reached else None,
                "people_count": people,
                "people": (
                    ungettext("%(count)s person helping", "%(count)s people helping", people, count=helpers.commify(people))
                    if people >= MIN_PEOPLE_SHOWN
                    else None
                ),
                # Counted, but too few to show: the row asks for help instead.
                "help_needed": bool(p and not finished and not reached and counted is not None and counted < MIN_PEOPLE_SHOWN),
            }
        )
    return trim_completed(cards)


def trim_completed(cards: list[dict]) -> list[dict]:
    """The running projects, then the COMPLETED_SHOWN most recently completed, plus the open one if it is older than those."""
    completed = sorted((c for c in cards if c["completed"]), key=lambda c: c["completed_at"], reverse=True)
    kept = [c for i, c in enumerate(completed) if i < COMPLETED_SHOWN or c["on"]]
    return [c for c in cards if not c["completed"]] + kept


def build_finished(card: dict) -> dict | None:
    """What an ended project shows in place of its tasks: how it finished, and the running project to go to next."""
    if not card["finished"]:
        return None
    people = card["people_count"]
    if card["percent"] is None:
        note = _("Thank you to everyone who helped.")
    elif card["reached"]:
        note = _("Together we reached the goal: %(percent)s%% of its details were filled in. Thank you to everyone who helped.", percent=card["percent"])
    elif people >= MIN_PEOPLE_SHOWN:
        note = ungettext(
            "%(count)s person filled in %(percent)s%% of its details. Thank you.",
            "%(count)s people filled in %(percent)s%% of its details. Thank you.",
            people,
            count=helpers.commify(people),
            percent=card["percent"],
        )
    else:
        note = _("%(percent)s%% of its details were filled in. Thank you to everyone who helped.", percent=card["percent"])
    running = initiatives.running()
    following = initiatives.headline() if running else None
    return {
        "title": _("This project reached its goal") if card["reached"] else _("This project has finished"),
        "note": note,
        "next_url": build_dashboard_url(initiative=initiative_param(following)) if following else "",
        "next_label": _("Go to %(project)s", project=initiatives.describe(following)["title"]) if following else "",
    }


def count_open(gaps: list[list] | None, fields: tuple[str, ...]) -> str:
    """Open tasks in ``fields`` across the initiative's gaps, for a filter chip; blank while the gaps are being built."""
    if gaps is None:
        return ""
    return helpers.commify(sum(initiatives.field_counts(gaps, f)["open"] for f in set(fields)))


def build_filter_rail(task: str, initiative: initiatives.Initiative, gaps: list[list] | None = None) -> dict:
    """The filter chips over the list: the whole project, then one per kind of task it asks about, each with its open count."""
    slug = initiative_param(initiative)
    visible = visible_filters(initiative.fields)
    filters = [
        {
            "label": label,
            "url": build_dashboard_url("" if task == fid else fid, initiative=slug),
            "on": task == fid,
            "track": fid,
            "count": count_open(gaps, fields),
        }
        # A filter over fields the initiative doesn't ask about still works by URL, but isn't linked.
        for fid, (label, fields) in visible.items()
    ]
    total = count_open(gaps, initiative.fields)
    # With every task done there is nothing to filter.
    shown = total != "0"
    # A one-kind project's whole list is that kind, so its chip stands alone and always on.
    if len(visible) == 1 and {f for _label, fields in visible.values() for f in fields} == set(initiative.fields):
        filters[0].update(on=True, url=build_dashboard_url(initiative=slug))
        return {"shown": shown, "all": None, "filters": filters}
    return {
        "shown": shown,
        "all": {
            "label": _("All project tasks"),
            "url": build_dashboard_url(initiative=slug),
            "on": not task,
            "track": "all",
            "count": total,
        },
        "filters": filters,
    }


def landing_figures() -> dict[str, str]:
    """Social proof on the public page, set as one sentence there. Hand-set round figures for now; revisit when a stats source exists."""
    return {"readers": "2M+", "books": "55M"}


def has_seen_intro(recent_saves: list) -> bool:
    """Whether a member skips the intro: they clicked through it before, or have already saved a task (any device)."""
    return web.cookies().get(INTRO_COOKIE) == "1" or bool(recent_saves)


def build_cta(user=None) -> dict:
    """The way in. A visitor needs a free account; a member goes straight to a task, and either click dismisses the intro."""
    if user:
        return {
            "heading": _("Ready when you are"),
            "label": _("Try a task"),
            "href": build_dashboard_url(base="/tasks/one"),
            "note": "",
            "secondary": [{"label": _("Browse all tasks"), "href": build_dashboard_url(), "track": "Browse"}],
            "intro": {"cookie": INTRO_COOKIE, "days": INTRO_COOKIE_DAYS},
        }
    return {
        "heading": _("Join in"),
        "label": _("Create an account"),
        "href": f"/account/create?{urlencode({'redirect': '/tasks'})}",
        "note": _("Tasks are open to anyone with a free Open Library account."),
        "secondary": [{"label": _("Already have one? Log in"), "href": f"/account/login?{urlencode({'redirect': '/tasks'})}", "track": "LogIn"}],
        "intro": None,
    }


def build_apply(user) -> dict | None:
    """The librarian pitch for members who aren't one yet. The form asks for a username, so it's prefilled."""
    if user.is_librarian_or_higher():
        return None
    return {
        "label": _("Become an Open Librarian"),
        "href": f"{APPLY_FORM_URL}?{urlencode({'usp': 'pp_url', APPLY_FORM_USERNAME_FIELD: user.get_username()})}",
        "note": _("Doing a lot of these? Open Librarians get more editing tools. Applying takes a few minutes."),
    }


def format_when(timestamp: str) -> str:
    """Relative time for a feed row's ISO timestamp; datestr compares naive datetimes."""
    then = datetime.fromisoformat(timestamp).astimezone(UTC).replace(tzinfo=None)
    return helpers.datestr(then, now=datetime.now(UTC).replace(tzinfo=None))


def build_feed() -> dict:
    """The feed's first rows plus what the script needs to keep it moving."""
    rows = feed.recent_rows(FEED_SIZE)
    for row in rows:
        row["when"] = format_when(row["timestamp"])
    return {
        "rows": rows,
        "url": "/tasks/feed.json",
        "cursor": str(len(rows)),
        "skeleton_rows": 0 if rows else FEED_SKELETON_ROWS,
    }


def render_landing(user=None):
    """The /tasks intro: what tasks are, who is doing them, how to join. Visitors always; members until they click through."""
    return render_contribute(
        "contribute/landing.html.jinja",
        _("Tasks"),
        cta=build_cta(user),
        figures=landing_figures(),
        feed=build_feed(),
        # A few appealing examples, not the full list.
        fields=[get_field_guides()[f].label for f in ("covers", "languages", "publishers", "number_of_pages")],
    )


class contribute_index(delegate.page):
    path = "/tasks"

    def GET(self):
        if not (user := accounts.get_current_user()):
            return render_landing()
        if not has_seen_intro(save.recent_saves(user.key)):
            return render_landing(user)
        initiative = get_initiative(query_param("initiative", ""))
        slug = initiative_param(initiative)
        task = normalize_filter(query_param("task", ""))
        rows = build_task_rows(task, initiative)
        gaps = initiatives.get_gaps(initiative)
        projects = build_initiative_cards(initiative)
        project = next(card for card in projects if card["on"])
        rail = build_filter_rail(task, initiative, gaps)
        if rail["all"] is None:
            task = task or rail["filters"][0]["track"]
        return render_contribute(
            "contribute/dashboard.html.jinja",
            _("Tasks"),
            rail=rail,
            # Through the /tasks/rows.json models, so first paint and the late fetch hand ol-task-rows the same JSON.
            rows=dump_rows(rows) if rows is not None else None,
            # While the pool builds, the script fetches the rows from here.
            rows_url=build_dashboard_url(task, base="/tasks/rows.json", initiative=slug) if rows is None else "",
            skeleton_rows=LIST_SKELETON_ROWS if rows is None else 0,
            heading=get_filter_headings()[task] if task else _("All project tasks"),
            empty=_("Nothing missing here right now. Thank you."),
            history_url=user.key,
            manage_url="/tasks/admin" if user.can_manage_tasks() else "",
            apply=build_apply(user),
            initiatives=projects,
            project=project,
            finished=build_finished(project),
            fine_print=initiatives.fine_print(initiative, site.get()),
        )


class contribute_one(delegate.page):
    """Do one task: a weighted random pick from the dashboard's current initiative and filter, straight to its task page.

    While the pool is still being built there is nothing to pick from, so this lands on the dashboard, which shows the wait.
    """

    path = "/tasks/one"

    def GET(self):
        initiative = get_initiative(query_param("initiative", ""))
        slug = initiative_param(initiative)
        task = normalize_filter(query_param("task", ""))
        require_login(build_dashboard_url(task, base=self.path, initiative=slug))
        exclude = tasks.key_of(query_param("exclude", ""))
        fld = query_param("field", "")

        def open_tasks(narrow: tuple[str, ...] | None = None) -> list[dict]:
            return [t for row in build_task_rows(task, initiative, narrow) or [] if row["book"]["key"] != exclude for t in row["tasks"]]

        # The field the user has been working on, until it runs out; a field outside the filter doesn't override it.
        if not (options := open_tasks((fld,)) if fld in get_filter_fields(task, initiative) else []) and not (options := open_tasks()):
            raise web.seeother(build_dashboard_url(task, initiative=slug))
        pick = random.choices(options, weights=[max(t["weight"], 1) for t in options])[0]
        # No field asked for means "Surprise me": the pick's field isn't the user's choice, so "Save and next" shouldn't stick to it.
        params = {"saved": query_param("saved", ""), "picked": query_param("picked", ""), "surprise": "" if fld else "1"}
        query = urlencode({k: v for k, v in params.items() if v})
        raise web.seeother(f"{pick['url']}{'&' if '?' in pick['url'] else '?'}{query}" if query else pick["url"])


def get_sibling_editions(edition) -> list:
    work = edition.works[0] if edition.works else None
    if not work:
        return []
    return [e for e in work.get_sorted_editions(keys=[edition.key]) if e.key != edition.key]


AUTHOR_WORKS_SHOWN = 5


def author_work_titles(author) -> list[str]:
    """The author's most-read works, the quickest way to tell them from someone else with the same name."""
    olid = author.key.split("/")[-1]
    result = get_solr().select(
        f"type:work AND author_key:{olid}", fields=["title"], rows=AUTHOR_WORKS_SHOWN, sort="readinglog_count desc", request_label="CONTRIBUTE_TASK"
    )
    return [d["title"] for d in result.docs if d.get("title")]


def build_author_field_rows(author, fld: str) -> list[dict]:
    """The author's record as the task page shows it: what tells this person from another of the same name, then the blank.

    Their dates are the card's byline already.
    """
    rows = [
        (_("Also known as"), ", ".join(str(n) for n in author.get("alternate_names") or [])),
        (_("Works"), ", ".join(author_work_titles(author))),
    ]
    out = [{"label": label, "value": value, "ask": False} for label, value in rows if value]
    out.append({"label": get_field_guides()[fld].label, "value": "", "ask": True})
    return out


def photo_suggestion(author) -> dict | None:
    """The photo the author's Wikidata item names, offered next to uploading one. The server copies it on save, so the page only shows it."""
    if not (url := save.wikidata_photo_url(author)):
        return None
    return {
        "url": f"{url}?width=360",
        "title": _("Photo from Wikimedia Commons"),
        "meta": _("Named on this author's Wikidata item"),
        "remote": True,
        # The file's own page, with its license and what it shows.
        "page_url": url.replace("/Special:FilePath/", "/File:"),
    }


def build_author_task_context(author, task: tasks.Task, back: str, initiative: str = "", surprise: bool = False, error: str = "", project: str = "") -> dict:
    """``build_task_context`` for an author's photo: a cover task's page, with what the record says about the person in place of the edition's details."""
    field_guide = get_field_guides()[task.field]
    header = build_author_header(author)
    return {
        "book": header,
        "task": {"key": task.key, "field": task.field, "url": build_task_url(task, back, initiative, surprise)},
        "initiative": initiative,
        "project": project or initiative,
        "is_identifier": False,
        "is_cover": True,
        "cover_suggestion": photo_suggestion(author),
        "field_guide": field_guide,
        "scope": build_scope(task.field, ""),
        "link_outs": build_author_link_outs(header["title"], str((author.get("remote_ids") or {}).get("wikidata") or "")),
        "book_tip": "",
        "links_by_title": False,
        "siblings": [],
        "sibling_total": 0,
        "tally": {"values": [], "more": 0, "unfilled": 0},
        "suggestions": [],
        "record_fields": build_author_field_rows(author, task.field),
        "evidence": markdown_excerpt(text_of(author.get("bio")), max_length=600),
        "choices": [],
        "many": None,
        "companion": None,
        "not_found_label": field_guide.not_found or _("I couldn't find it"),
        "list_url": build_dashboard_url(back, initiative=initiative),
        "skip_url": build_next_url(back, task, saved=False, initiative=initiative, surprise=surprise),
        "languages": [],
        "error": error,
        "shared": None,
        "value": "",
        "note": "",
        "note_max": initiatives.NOTE_MAX,
        "receipt": None,
    }


def build_task_context(
    edition,
    task: tasks.Task,
    back: str,
    initiative: str = "",
    surprise: bool = False,
    error: str = "",
    value: str = "",
    many: Sequence[str] = (),
    note: str = "",
    project: str = "",
    shared: dict | None = None,
) -> dict:
    if tasks.is_author(edition):
        return build_author_task_context(edition, task, back, initiative, surprise, error, project)
    field_guide = get_field_guides()[task.field]
    others = get_sibling_editions(edition) if field_guide.show_siblings else []
    siblings = build_sibling_rows(task.field, others)
    tally = count_sibling_values(task.field, others)
    book = build_book_header(edition)
    # The subjects' genre hints, on the genre page and on the form page where the genres follow a "Fiction".
    hints = genre_hints(edition) if GENRES in (task.field, tasks.COMPANIONS.get(task.field)) else {}
    hits = sorted({s for subjects in hints.values() for s in subjects})
    companion = build_companion(edition, task.field, many, suggested=hints)
    return {
        "book": book,
        "task": {
            "key": task.key,
            "field": task.field,
            "url": build_task_url(task, back, initiative, surprise),
        },
        "initiative": initiative,
        # The form names its project outright, even the headline one its URLs leave out, so a save is credited to the
        # project the task came from if the headline changes before it is submitted.
        "project": project or initiative,
        "is_identifier": task.field in save.NORMALIZERS,
        "is_cover": task.field == "covers",
        # Offered as one of the cover choices, next to uploading one.
        "cover_suggestion": {
            "url": AMAZON_COVER.format(isbn10=isbn10),
            "isbn10": isbn10,
            "title": _("Cover from Amazon"),
            "meta": _("Found by ISBN %(isbn)s", isbn=isbn10),
        }
        if task.field == "covers" and (isbn10 := edition.get_isbn10())
        else None,
        "field_guide": field_guide,
        "scope": build_scope(task.field, book["edition_line"]),
        "link_outs": build_link_outs(
            field_guide,
            book["isbn13"],
            title=book["title"],
            authors=book["authors"],
            lccn=next((str(n).strip() for n in edition.get("lccn") or [] if str(n).strip()), ""),
            speculative=field_guide.isfdb and is_speculative(genre_labels(edition)),
        ),
        "book_tip": book_tip(field_guide, book["scan_url"], edition),
        # Without an ISBN the links search on the title and author, and the page says so.
        "links_by_title": not book["isbn13"],
        # Nothing to compare against when no other edition has a value.
        "siblings": siblings if any(s["value"] for s in siblings) else [],
        "sibling_total": len(others),
        "tally": tally,
        # Quick picks for the answer, only where the other editions are good evidence for this one.
        "suggestions": tally["values"][:3] if field_guide.suggest_from_siblings else [],
        "record_fields": build_work_field_rows(edition, task.field, hits) if task.field in tasks.WORK_FIELDS else build_edition_field_rows(edition, task.field),
        # A judgment: the description, when there is one, is a clue beside the lookups.
        "evidence": build_evidence(edition) if field_guide.choices else None,
        "choices": build_choices(field_guide, reveals=companion["field"] if companion else ""),
        "many": build_many(field_guide, many, suggested=hints),
        "companion": companion,
        "not_found_label": field_guide.not_found or _("I couldn't find it"),
        "list_url": build_dashboard_url(back, initiative=initiative),
        # Moving on without an answer records nothing; "I couldn't find it" is the one that counts.
        "skip_url": build_next_url(back, task, saved=False, initiative=initiative, surprise=surprise),
        "languages": save.language_options() if task.field == "languages" else [],
        "error": error,
        # An ISBN other editions already carry: the page lists them, and saving the same ISBN again goes through.
        "shared": shared,
        "value": value,
        "note": note,
        "note_max": initiatives.NOTE_MAX,
        # Only "Save and next" brings a receipt; the error re-render never does.
        "receipt": None,
    }


def build_fill_steps(current: str, open_now: Sequence[str], trail: dict[str, str]) -> list[dict]:
    """The drawer's checklist, in page order: each field this run dealt with or can still ask for. None for a single field."""
    shown = [f for f in book_page.FIELDS if f == current or f in trail or f in open_now]
    if len(shown) < 2:
        return []
    labels = get_field_guides()
    return [{"field": f, "label": labels[f].label, "state": "current" if f == current else trail.get(f, "todo")} for f in shown]


def build_fill_receipt(fld: str, outcome: str, value: str = "") -> dict:
    """What the drawer just did with ``fld``, shown above the next question."""
    return {"field": fld, "label": get_field_guides()[fld].label, "outcome": outcome, "value": value}


def build_fill_context(
    edition,
    fld: str,
    error: str = "",
    value: str = "",
    note: str = "",
    steps: Sequence[dict] = (),
    trail: str = "",
    receipt: dict | None = None,
    skip_to: str = "",
    undone: str = "",
) -> dict:
    """What the book page's drawer shows for one empty field: the task page's question, answer and lookups, without the
    record around them, since the page beside the drawer is the record. ``trail`` is the run so far (``book_page.parse_trail``),
    ``receipt`` the field just dealt with, ``skip_to`` the field "Skip" opens, and ``undone`` a field whose save was just taken back."""
    field_guide = get_field_guides()[fld]
    book = build_book_header(edition)
    others = get_sibling_editions(edition) if field_guide.suggest_from_siblings else []
    return {
        "book": book,
        "field": fld,
        "url": f"{book_page.URL}/{book['olid']}/{fld}",
        "field_guide": field_guide,
        "scope": build_scope(fld, book["edition_line"]),
        "link_outs": build_link_outs(
            field_guide,
            book["isbn13"],
            title=book["title"],
            authors=book["authors"],
            lccn=next((str(n).strip() for n in edition.get("lccn") or [] if str(n).strip()), ""),
            speculative=field_guide.isfdb and is_speculative(genre_labels(edition)),
        ),
        "links_by_title": not book["isbn13"],
        "book_tip": book_tip(field_guide, book["scan_url"], edition),
        # Quick picks for the answer, only where the other editions are good evidence for this one.
        "suggestions": count_sibling_values(fld, others)["values"][:3],
        "languages": save.language_options() if fld == "languages" else [],
        "not_found_label": field_guide.not_found or _("I couldn't find it"),
        "error": error,
        "value": value,
        "note": note,
        "note_max": initiatives.NOTE_MAX,
        "steps": steps,
        "trail": trail,
        "receipt": receipt,
        "skip_to": skip_to,
        "undone": undone,
    }


def format_answer(fld: str, raw: str) -> str:
    """A just-saved answer as the page shows it. Read from the answer: the record may still come back cached from before the save."""
    if fld == "languages":
        wanted = raw.strip().casefold()
        return next((o["label"] for o in save.language_options() if wanted in (o["value"].casefold(), o["label"].casefold())), raw.strip())
    return " ".join(raw.split())


def build_fill_done(fld: str, outcome: str, value: str, trail: dict[str, str], steps: Sequence[dict] = ()) -> dict:
    """The drawer once nothing is left to ask in this run: what the run added and couldn't find. ``fld`` and ``outcome``
    are the last field dealt with, so the page can show it; ``steps`` hold any skipped field still left open."""
    labels = get_field_guides()
    return {
        "field": fld,
        "outcome": outcome,
        "value": value,
        "receipt": build_fill_receipt(fld, outcome, value),
        "saved": [labels[f].label for f, o in trail.items() if o == "saved"],
        "not_found": [labels[f].label for f, o in trail.items() if o == "notfound"],
        "complete": not any(step["state"] == "skipped" for step in steps),
        "steps": steps,
        "trail": book_page.format_trail(trail),
    }


def build_shared_isbn(e: save.SharedIsbn, limit: int = 3) -> dict:
    """The editions already carrying an ISBN, each as a link with its publisher and year to compare against."""
    editions = []
    for ed in site.get().get_many(e.others[:limit]):
        about = " · ".join(str(p) for p in [*(ed.get("publishers") or [])[:1], ed.get("publish_date")] if p)
        editions.append({"url": ed.key, "title": ed.get("title") or ed.key.rsplit("/", maxsplit=1)[-1], "about": about})
    return {"isbn": e.isbn, "editions": editions, "more": max(0, len(e.others) - limit)}


TASK_PATH = rf"/tasks/task/(OL\d+[MA])/({'|'.join(tasks.POINTS)})"


def get_back_filter() -> str:
    return normalize_filter(query_param("back", ""))


def build_receipt(saved: str, picked: str = "") -> dict | None:
    """The previous task's "Just saved" callout, from a ``OL…M/field`` key, when "Save and next" brought us here.

    None when the field is still empty, as there's nothing saved to show. A cover has no text value; the image is its value.
    """
    olid, _sep, fld = saved.partition("/")
    if fld not in get_field_guides() or not (edition := site.get().get(tasks.key_of(olid))):
        return None
    field_label, value = describe_saved(edition, fld, picked)
    cover_url = record_image_url(edition)
    if not value and not (fld in tasks.IMAGE_FIELDS and cover_url):
        return None
    return {
        "kind": "author" if tasks.is_author(edition) else "book",
        "field_label": field_label,
        "title": edition.get("name") if tasks.is_author(edition) else edition.title,
        "value": value,
        "url": edition.url(),
        "cover_url": cover_url,
    }


def get_record_or_404(olid: str, fld: str):
    """The edition or author a task's URL names. A merged or deleted one is gone, and so is a field asked of the wrong kind of record."""
    record = site.get().get(tasks.key_of(olid))
    if not record or record.type.key != ("/type/author" if olid.endswith("A") else "/type/edition") or (fld in tasks.AUTHOR_FIELDS) != tasks.is_author(record):
        raise web.notfound()
    return record


def render_nothing_page(edition, fld: str, back: str, initiative: str = ""):
    label = get_field_guides()[fld].label
    return render_contribute(
        "contribute/nothing.html.jinja",
        _("Nothing to fill in here"),
        book=dump_book(build_header(edition)),
        field_label=label,
        on_work=fld in tasks.WORK_FIELDS,
        list_url=build_dashboard_url(back, initiative=initiative),
    )


def build_work_answers(edition, fld: str, i) -> dict[str, list[str]]:
    """What a work task saves: its own field, plus the companion's picks when "Fiction" opened it and the book is open for it."""
    answers = {fld: list(i.genres) if fld == GENRES else [i.value]}
    if tasks.COMPANIONS.get(fld) == GENRES and i.genres and i.value == tag_key_named(LITERARY_FORMS, "fiction") and tasks.task_for(edition, GENRES):
        answers[GENRES] = list(i.genres)
    return answers


def answers_label(fields: list[str]) -> str:
    """The saved fields for the edit comment, as one phrase."""
    labels = [get_field_guides()[f].label for f in fields]
    return _("%(first)s and %(second)s", first=labels[0], second=labels[1]) if len(labels) == 2 else labels[0]


def build_done_url(olid: str, fld: str, choice: str, back: str, initiative: str, surprise: bool = False, picked: str = "") -> str:
    params = {"choice": choice, "picked": picked, "back": back, "initiative": initiative, "surprise": "1" if surprise else ""}
    return f"/tasks/task/{olid}/{fld}/done?{urlencode({k: v for k, v in params.items() if v})}"


class contribute_task(delegate.page):
    path = TASK_PATH

    def GET(self, olid, fld):
        require_login(f"/tasks/task/{olid}/{fld}")
        back = get_back_filter()
        edition = get_record_or_404(olid, fld)
        initiative = get_task_initiative(query_param("initiative", ""), edition.key, fld)
        slug = initiative_param(initiative)
        if not (task := tasks.task_for(edition, fld)):
            return render_nothing_page(edition, fld, back, slug)
        receipt = build_receipt(query_param("saved", ""), query_param("picked", ""))
        context = build_task_context(edition, task, back, slug, surprise=bool(query_param("surprise", "")), project=initiative.slug) | {"receipt": receipt}
        return render_contribute("contribute/task.html.jinja", get_field_guides()[fld].question, **context)

    def POST(self, olid, fld):
        user = require_login(f"/tasks/task/{olid}/{fld}")
        i = web.input(value="", genres=[], note="", back="", initiative="", project="", surprise="", confirmed="", shared_isbn="", then="", file={})
        # Drop the upload's field storage, as the add-cover page does.
        web.ctx.pop("_fieldstorage", None)
        # Same check as the edit form; it also stops read-only and blocked accounts. Only the text is checked: not the image, not the picked keys.
        if spamcheck.is_spam(web.storage((k, v) for k, v in i.items() if isinstance(v, str)), allow_privileged_edits=True):
            return render_template("message.html", "Oops", "Something went wrong. Please try again later.")
        back = normalize_filter(i.back)
        # A task opened before its initiative was hidden still saves toward it. The form names its project; the URL's
        # ``initiative`` covers a form rendered before it did.
        initiative = initiatives.get(i.project or i.initiative, hidden=True) or initiatives.headline()
        slug = initiative_param(initiative)
        surprise = bool(i.surprise)
        edition = get_record_or_404(olid, fld)
        if not (task := tasks.task_for(edition, fld)):
            return render_nothing_page(edition, fld, back, slug)
        if i.then == "notfound" or (is_choice_list(fld) and i.value == UNSURE):
            # "Not sure" counts like "I couldn't find it": enough people and the gap is set aside.
            initiatives.record_not_found(site.get(), edition.key, fld, user.key, i.note)
            if i.then == "next":
                raise web.seeother(build_next_url(back, task, saved=False, initiative=slug, surprise=surprise))
            raise web.seeother(build_done_url(olid, fld, "unsure", back, slug, surprise))
        field_guide = get_field_guides()[fld]
        picked = ""
        try:
            if field_guide.confirm and not i.confirmed:
                if fld in tasks.AUTHOR_FIELDS:
                    raise save.InvalidAnswer(_("Check that it's this author, and tick the box to say so."))
                raise save.InvalidAnswer(_("Check that it matches this edition, and tick the box to say so."))
            if fld == "photos":
                save.save_photo(edition, i.file, suggested=i.get("cover_choice") == "suggested", initiative=initiative.slug)
            elif fld == "covers":
                save.save_cover(edition, i.file, from_amazon=i.get("cover_choice") == "suggested", initiative=initiative.slug)
            elif fld in tasks.WORK_FIELDS:
                answers = build_work_answers(edition, fld, i)
                save.save_work_answers(work_of(edition), answers, answers_label(list(answers)), i.note, initiative=initiative.slug)
                picked = picked_param(answers)
            else:
                save.save_answer(edition, fld, i.value, field_guide.label, i.note, initiative=initiative.slug, shared_ok=i.shared_isbn)
        except save.InvalidAnswer as e:
            shared = build_shared_isbn(e) if isinstance(e, save.SharedIsbn) else None
            context = build_task_context(
                edition, task, back, slug, surprise=surprise, error=str(e), value=i.value, many=i.genres, note=i.note, project=initiative.slug, shared=shared
            )
            return render_contribute("contribute/task.html.jinja", field_guide.question, **context)
        if i.then == "next":
            raise web.seeother(build_next_url(back, task, saved=True, initiative=slug, surprise=surprise, picked=picked))
        raise web.seeother(build_done_url(olid, fld, "saved", back, slug, surprise, picked=picked))


class contribute_done(delegate.page):
    path = TASK_PATH + "/done"

    def GET(self, olid, fld):
        require_login(f"/tasks/task/{olid}/{fld}/done")
        back = get_back_filter()
        edition = get_record_or_404(olid, fld)
        initiative = get_task_initiative(query_param("initiative", ""), edition.key, fld)
        slug = initiative_param(initiative)
        field_guides = get_field_guides()
        choice = query_param("choice", "")
        saved = choice == "saved"
        not_found = choice == "unsure"
        same_book = [build_task_summary(t, field_guides, back, slug) for t in tasks.tasks_for(edition) if t.field != fld and t.field in initiative.fields]
        # A work answer lands in the work's history.
        edited = work_of(edition) if fld in tasks.WORK_FIELDS and work_of(edition) else edition
        field_label, value = describe_saved(edition, fld, query_param("picked", "")) if saved else (field_guides[fld].label, "")
        not_found_label = field_guides[fld].not_found or _("I couldn't find it")
        return render_contribute(
            "contribute/done.html.jinja",
            _("Saved") if saved else not_found_label if not_found else _("Skipped"),
            book=dump_book(build_header(edition)),
            field_label=field_label,
            saved=saved,
            not_found_label=not_found_label if not_found else "",
            value=value,
            cover_url=record_image_url(edition) if saved and fld in tasks.IMAGE_FIELDS else "",
            history_url=f"{edited.key}?m=history",
            same_book=[TaskSummary.model_validate(t).model_dump() for t in same_book],
            next_url=build_next_url(back, tasks.Task(olid, fld), saved=False, initiative=slug, surprise=bool(query_param("surprise", ""))),
            list_url=build_dashboard_url(back, initiative=slug),
        )
