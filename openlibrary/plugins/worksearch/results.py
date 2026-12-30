"""The data behind the search_result macro in macros/SearchResultsWork.html.jinja: one search-result row.

Every record lookup and URL is worked out here, so the template only renders,
and the FastAPI page can pass its own request's user.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote as urlquote

import web
from markupsafe import Markup, escape

from openlibrary.book_providers import get_book_provider, get_cover_url
from openlibrary.core.helpers import extract_year, sanitize, urlsafe
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.loan_status import LoanStatus
from openlibrary.plugins.upstream.mybooks import shelf_button_for
from openlibrary.plugins.upstream.utils import commify_list, convert_iso_to_marc, entity_decode, get_language, get_language_name, subject_name_to_key, today
from openlibrary.plugins.worksearch.series import SeriesEdge, series_olid, solr_doc_series
from openlibrary.utils.request_context import get_preferred_lang, get_print_disabled, get_request_lang

if TYPE_CHECKING:
    from collections.abc import Sequence

    from openlibrary.accounts.model import User
    from openlibrary.core.fulltext import FulltextRow


# HTML handed in by a caller: Markup, a rendered Templetor macro, or plain text.
type CallerHtml = Markup | web.template.TemplateResult | str | None


@dataclass(frozen=True)
class Chapter:
    """One matching chapter: the highlighted HTML around the match, and its page link when there is one."""

    before: Markup
    match: Markup
    pagenum: str | None
    url: str | None


@dataclass(frozen=True)
class SubjectChip:
    href: str
    html: Markup


@dataclass(frozen=True)
class IaPreview:
    id: str
    url: str

    @property
    def img_url(self) -> str:
        return f"//archive.org/services/img/{self.id}"


@dataclass(frozen=True)
class FeedEntry:
    """A reading-log line on the row: who put the book on which shelf, and when."""

    username: str
    shelf: str
    updated: datetime

    @property
    def shelf_url(self) -> str:
        return f"/people/{self.username}/books/{self.shelf.replace(' ', '-')}"

    @property
    def shelf_label(self) -> str:
        labels = {
            "want to read": _("Want to Read"),
            "currently reading": _("Currently Reading"),
            "already read": _("Already Read"),
            "stopped reading": _("Stopped Reading"),
        }
        return labels.get(self.shelf, self.shelf)


@dataclass(frozen=True)
class TrendingBadge:
    """How a work is trending: its z-score, and its daily scores for the last week then this hour's."""

    z_score: float
    scores: list[int]

    @property
    def arrow(self) -> str:
        for floor, arrow in ((4, "🡽"), (2, "⇗"), (0.5, "↗"), (-0.5, "↔"), (-2, "↘"), (-4, "⇘")):
            if self.z_score >= floor:
                return arrow
        return "🡾"

    @property
    def bars(self) -> list[tuple[int, int]]:
        """Each score with its bar height in pixels: scaled so the top score (at least 40) is 16px, and never under 2px."""
        top = max(*self.scores, 40)
        return [(score, max(int(score / top * 16), 2)) for score in self.scores]


@dataclass(frozen=True)
class SearchResultRow:
    """What one row of the search results needs, with every lookup already done."""

    ocaid: str | None
    work_edition_url: str
    work_edition_all_url: str
    full_title: str
    full_work_title: str
    title_year: int | str | None
    first_publish_year: int | None
    edition_count: int
    ebook_count: int
    cover: str
    cover_w: int
    cover_h: int
    log: FeedEntry | None
    series: list[SeriesEdge]
    author_data: list[dict] | None
    subjects: list[SubjectChip]
    chapters: list[Chapter]
    ia_previews: list[IaPreview]
    languages_display: str | None
    language_count: int
    # The language(s) of the readable copy this row opens, when the reader might not expect them
    readable_languages: str | None
    ratings_count: int
    ratings_average: float | None
    want_to_read_count: int
    trending_badge: TrendingBadge | None
    shelf_button: Markup | None
    loan_status: LoanStatus | None
    show_work_title: bool
    is_orphan: bool
    # Extra attributes for the row's <li>, from the caller
    attrs: Markup | None
    blur: bool
    shelf_on_cover: bool
    lazy_cover: bool
    show_librarian_extras: bool
    extra: Markup | None
    decorations: Markup | None
    rating: Markup | None
    # A list seed's note: patron-written, so sanitized here whatever the caller did
    footer: Markup | None


@dataclass(frozen=True)
class FulltextHit:
    """One search-inside hit: the book's search row, or None for a scan with no Open Library edition."""

    fulltext: FulltextRow
    row: SearchResultRow | None


def _html(value: CallerHtml) -> Markup | None:
    """HTML a caller passed: Markup and rendered Templetor are trusted, and a plain string is text, so escaped."""
    if not value:
        return None
    if isinstance(value, web.template.TemplateResult):
        return Markup(str(value))  # Templetor escaped it when it rendered
    return escape(value)


def _trending_badge(doc: Any) -> TrendingBadge:
    weekday = today().weekday()
    daily = [doc.get(f"trending_score_daily_{day % 7}", 0) for day in range(weekday, weekday - 7, -1)]
    return TrendingBadge(doc["trending_z_score"], [*reversed(daily), doc.get("trending_score_hourly_sum", 0)])


def _series_edges(doc: Any, doc_type: str, totals: dict[str, int] | None, page_series: str | None) -> list[SeriesEdge]:
    series: list[tuple[str, str | None, str | None]] = []
    if doc_type == "infogami_work":
        series = [
            (edge["series"]["key"], edge["series"].get("name"), edge.get("position"))
            for edge in doc.get("series") or []
            if edge.get("series") and edge["series"].get("key")
        ]
    elif doc_type.startswith("solr_"):
        series = solr_doc_series(doc)
    edges = []
    for key, name, position in series:
        olid = series_olid(key)
        edges.append(SeriesEdge(olid, name or olid, position, (totals or {}).get(olid), show_name=olid != page_series))
    return edges


def _author_data(doc: Any, doc_type: str, edition_work: Any) -> list[dict] | None:
    authors = None
    if doc_type == "infogami_work":
        authors = doc.get_authors()
    elif doc_type == "infogami_edition":
        authors = edition_work.get_authors() if edition_work else doc.get_authors()
    elif doc_type.startswith("solr_"):
        if "authors" in doc:
            authors = doc["authors"]
        elif "author_key" in doc:
            authors = [{"key": "/authors/" + key, "name": name} for key, name in zip(doc["author_key"], doc["author_name"])]
    if not authors:
        return None
    if doc_type.startswith("infogami_"):
        # Author objects: `get` of a field they lack, such as "url", loads /type/author to look for a backreference.
        return [{"name": a.get("name"), "url": a.key} for a in authors]
    return [
        {
            "name": a.get("name") or a.get("author", {}).get("name"),
            "url": a.get("url") or a.get("key") or a.get("author", {}).get("url") or a.get("author", {}).get("key"),
        }
        for a in authors
    ]


def _chapters(selected_ed: Any, highlighting: dict | None) -> list[Chapter]:
    rows = []
    for chapter in (highlighting or {}).get("chapter", []):
        if not chapter.strip():
            continue
        ed_olid, rest = chapter.split(" | ", 1)
        if "/books/" + ed_olid != selected_ed.get("key"):
            continue
        parts = rest.split("|")
        if len(parts) < 3:
            parts = ["", chapter, ""]
        pagenum = None
        if parts[2].strip():
            pagenum = entity_decode(parts[2].replace("<em>", "").replace("</em>", "")).strip()
        ia_id = (selected_ed.get("ia") or [None])[0]
        is_link = bool(pagenum and pagenum.isdigit() and ia_id)
        before = parts[0]
        if before.strip() and not before.strip().endswith("."):
            before = before.strip() + ". "
        # Solr's highlighter escapes the text (hl.encoder=html), so only its <em> tags are markup.
        rows.append(Chapter(Markup(before), Markup(parts[1]), pagenum, f"https://archive.org/details/{ia_id}/page/{pagenum}" if is_link else None))
    return rows


def _readable_languages(edition: Any, language_filter: Sequence[str]) -> str | None:
    """The edition's language(s), when it is readable and its language may surprise the reader.

    With no language filter, that is any language but the site's. With several, it is always
    named, as it could be any of them. With one, every result is already in it.

    Keep in step with `readableLanguageMismatch` and `readableEditionLanguages` in search-modal/constants.js.
    """
    readable = {"public", "borrowable"} | ({"printdisabled"} if get_print_disabled() else set())
    codes = edition.get("language") or []
    if not codes or edition.get("ebook_access") not in readable or len(language_filter) == 1:
        return None
    user_lang = get_request_lang()
    if not language_filter and (convert_iso_to_marc(get_preferred_lang()) or "eng") in codes:
        return None
    keys = [f"/languages/{code}" for code in codes if code not in ("und", "mul")]
    names = [str(get_language_name(key, user_lang)) for key in keys if get_language(key)]
    if not names:
        return None
    return ", ".join(names[:2]) + (", …" if len(names) > 2 else "")


def build_search_result_row(  # noqa: PLR0913 - mirrors the template's interface
    doc: Any,
    *,
    user: User | None,
    decorations: CallerHtml = None,
    cta: bool = True,
    availability: dict | None = None,
    extra: CallerHtml = None,
    attrs: CallerHtml = None,
    rating: CallerHtml = None,
    highlighting: dict | None = None,
    show_librarian_extras: bool = False,
    include_dropper: bool = False,
    blur: bool = False,
    footer: CallerHtml = None,
    seq_index: int | None = None,
    show_title_year: bool = False,
    reading_states: dict | None = None,
    layout: str | None = None,
    language_filter: Sequence[str] | None = None,
    debug: bool = False,
    series_totals: dict[str, int] | None = None,
    page_series: str | None = None,
) -> SearchResultRow:
    """One search result row's data, with every lookup done.

    :param doc: a Solr or Infogami work or edition.
    :param user: the reader, already looked up; None for a visitor.
    :param decorations: caller HTML (see `CallerHtml`), as are `extra`, `attrs`, `rating` and `footer`; a plain string is escaped.
    :param cta: build the read/borrow call to action.
    :param availability: the doc's availability, when the caller fetched it.
    :param highlighting: Solr's highlighting for the doc, for its subject and chapter matches.
    :param include_dropper: show the shelf button.
    :param reading_states: `get_reading_states()` for the whole page, keyed by work key, so a page is one round of
        queries; left out, the shelf button looks its own up.
    :param seq_index: the row's place on the page; covers after the fourth load lazily.
    :param layout: "grid" puts the shelf button on the cover.
    :param language_filter: the languages the search is limited to, for the row to say when its readable copy is in
        another language; None never says.
    :param debug: keep how long the loan lookups took, to print.
    :param series_totals: `get_series_totals()` for the whole page, keyed by series OLID; left out, the series chip
        gives the book's place without the series' total.
    :param page_series: the OLID of the series whose page lists the row; its chip leaves out the series' name.
    """
    doc_type = (
        "infogami_work"
        if doc.get("type", {}).get("key") == "/type/work"
        else "infogami_edition"
        if doc.get("type", {}).get("key") == "/type/edition"
        else "solr_work"
        if not doc.get("editions")
        else "solr_edition"
    )

    # Depending on where we come from, editions is either a dict with docs, or a list.
    editions = doc.get("editions") or []
    if isinstance(editions, dict):
        editions = editions.get("docs") or []

    selected_ed = editions[0] if doc_type == "solr_edition" and editions else doc
    # Written onto the edition, not just passed along: its cover, its provider and its
    # lending state are all read from the edition's own availability.
    selected_ed["availability"] = selected_ed.get("availability", {}) or doc.get("availability", {}) or availability or {}
    ocaid = (selected_ed.get("ia") and selected_ed["ia"][0]) or selected_ed.get("ocaid")
    key = doc["key"]

    book_url = doc.url() if doc_type.startswith("infogami_") else f"{key}/{urlsafe(doc.get('title', '-'))}"

    if doc_type == "solr_edition":
        work_edition_url = f"{book_url}?edition=" + urlquote("key:" + selected_ed["key"])
    else:
        provider = get_book_provider(doc)
        if provider and doc_type.endswith("_work"):
            work_edition_url = f"{book_url}?edition=" + urlquote(provider.get_best_identifier_slug(doc))
        else:
            work_edition_url = book_url

    work_edition_all_url = work_edition_url + ("&mode=all" if "?" in work_edition_url else "?mode=all")

    edition_work = doc["works"][0] if doc_type == "infogami_edition" and doc.get("works") else None

    full_title = selected_ed.get("title", "") + (": " + selected_ed["subtitle"] if selected_ed.get("subtitle") else "")
    if doc_type == "infogami_edition" and edition_work:
        # Most works have no subtitle, and Infogami's `get` of a work's missing field loads /type/work to look for a backreference.
        # `in` would iterate the Thing's data without loading it; `keys()` loads it.
        work_subtitle = edition_work["subtitle"] if "subtitle" in edition_work.keys() else None  # noqa: SIM118
        full_work_title = edition_work.get("title", "") + (": " + work_subtitle if work_subtitle else "")
    else:
        full_work_title = doc.get("title", "") + (": " + doc["subtitle"] if doc.get("subtitle") else "")

    # Only data already on the record; never a second lookup.
    title_year = None
    if show_title_year:
        if doc_type.startswith("solr_"):
            title_year = doc.get("first_publish_year")
        elif doc_type == "infogami_edition":
            title_year = extract_year(selected_ed.get("publish_date") or "") or None
        elif doc_type == "infogami_work":
            title_year = extract_year(doc.get("first_publish_date") or "") or None

    shelf_button = None
    if include_dropper:
        button = shelf_button_for(doc, variant=("icon" if layout == "grid" else "split"), reading_states=reading_states, user=user, user_known=True)
        shelf_button = Markup(button) if button else None

    cover_url = get_cover_url(selected_ed)
    cover = cover_url or "/static/images/icons/avatar_book-sm.png"
    # width/height reserve layout space before the cover loads (CLS). Solr dimensions
    # describe cover_i, so use them only when that is the image shown.
    # The avatar placeholder is 84x115; a cover of unknown size reserves a 2:3 book.
    cover_w, cover_h = 84, 115
    if cover_url:
        shows_cover_i = selected_ed.get("cover_i") and (f"/b/id/{selected_ed['cover_i']}-") in cover_url
        dims = (selected_ed.get("cover_width"), selected_ed.get("cover_height")) if shows_cover_i else (None, None)
        cover_w, cover_h = (int(dims[0]), int(dims[1])) if dims[0] and dims[1] else (180, 270)

    languages = doc.get("languages") or []
    language_count = len(languages) if languages and doc_type in ("infogami_work", "solr_work") else 0
    languages_display = None
    if language_count:
        user_lang = get_request_lang()
        languages_display = commify_list([get_language_name(lang.key if hasattr(lang, "key") else "/languages/" + lang, user_lang) for lang in languages])

    loan_status = None
    if cta:
        loan_status = LoanStatus.build(
            selected_ed,
            user=user,
            learn_more_url=work_edition_url,
            debug=debug,
        )

    return SearchResultRow(
        ocaid=ocaid,
        work_edition_url=work_edition_url,
        work_edition_all_url=work_edition_all_url,
        full_title=full_title,
        full_work_title=full_work_title,
        title_year=title_year,
        first_publish_year=doc.get("first_publish_year"),
        edition_count=doc.get("edition_count") or 0,
        ebook_count=len(doc.get("ia") or []),
        cover=cover,
        cover_w=cover_w,
        cover_h=cover_h,
        log=FeedEntry(log["username"], log["shelf"], log["updated"]) if (log := doc.get("log")) else None,
        series=_series_edges(doc, doc_type, series_totals, page_series),
        author_data=_author_data(doc, doc_type, edition_work),
        subjects=[
            # Highlighted by Solr with hl.encoder=html, like the chapters.
            SubjectChip(subject_name_to_key(entity_decode(subj.replace("<em>", "").replace("</em>", ""))), Markup(subj))
            for subj in (highlighting or {}).get("subject", [])
        ],
        chapters=_chapters(selected_ed, highlighting),
        ia_previews=[IaPreview(ia, f"{book_url}?edition=ia:{urlquote(ia)}") for ia in (doc.get("ia") or [])[1:6]],
        languages_display=languages_display,
        language_count=language_count,
        readable_languages=_readable_languages(selected_ed, language_filter) if doc_type == "solr_edition" and language_filter is not None else None,
        ratings_count=doc.get("ratings_count") or 0,
        ratings_average=doc.get("ratings_average"),
        want_to_read_count=doc.get("want_to_read_count") or 0,
        trending_badge=_trending_badge(doc) if show_librarian_extras and doc.get("trending_z_score") is not None else None,
        shelf_button=shelf_button,
        loan_status=loan_status,
        show_work_title=doc_type == "solr_edition" or (doc_type == "infogami_edition" and edition_work is not None),
        is_orphan=(doc_type.startswith("solr_") and key.endswith("M")) or (doc_type == "infogami_edition" and not edition_work),
        attrs=_html(attrs),
        blur=blur,
        shelf_on_cover=layout == "grid",
        lazy_cover=seq_index is not None and seq_index > 3,
        show_librarian_extras=show_librarian_extras,
        extra=_html(extra),
        decorations=_html(decorations),
        rating=_html(rating),
        footer=Markup(sanitize(str(footer))) if footer else None,
    )


def build_fulltext_hits(
    rows: list[FulltextRow],
    *,
    user: User | None,
    reading_states: dict | None = None,
    cta: bool = True,
    include_dropper: bool = False,
    debug: bool = False,
) -> list[FulltextHit]:
    """Each search-inside hit with its book's search row.

    `user` and `reading_states` are the page's own lookups, so no row looks up the
    reader or their shelves. The editions' works are still read from Infobase.
    """
    return [
        FulltextHit(
            row,
            build_search_result_row(
                row.edition,
                user=user,
                cta=cta,
                availability=row.availability,
                include_dropper=include_dropper,
                reading_states=reading_states,
                seq_index=seq_index,
                show_title_year=True,
                debug=debug,
            )
            if row.edition
            else None,
        )
        for seq_index, row in enumerate(rows)
    ]
