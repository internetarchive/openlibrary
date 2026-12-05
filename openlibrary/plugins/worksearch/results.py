"""The data behind macros/SearchResultsWork.html.jinja: one search-result row.

The template used to compute all of this in a `$code:` block, including record
lookups and URL building. Building it here keeps the logic in Python and lets
the FastAPI page pass its own request's user.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote as urlquote

from markupsafe import Markup

from openlibrary.book_providers import get_book_provider, get_cover_url
from openlibrary.core.helpers import commify, datestr, datetimestr_utc, extract_year, format_decimal, sanitize, truncate, urlsafe
from openlibrary.core.jinja import render_jinja_template
from openlibrary.plugins.upstream.borrow import datetime_from_isoformat
from openlibrary.plugins.upstream.loan_status import LoanStatusData, build_loan_status
from openlibrary.plugins.upstream.mybooks import shelf_button_for
from openlibrary.plugins.upstream.utils import commify_list, entity_decode, get_language_name, get_preserve_intent_attrs, render_once, subject_name_to_key, today
from openlibrary.utils.request_context import get_request_lang

MAX_RENDERED_AUTHORS = 9

# `user` unset: the caller does not know it, so resolve the request's user.
_UNSET = object()


@dataclass(frozen=True)
class SeriesEdge:
    key: str
    name: str | None
    position: str | None


@dataclass(frozen=True)
class Chapter:
    """One matching chapter: the raw highlighted HTML around the match, and its page link when there is one."""

    before: str
    match: str
    pagenum: str | None
    url: str | None


@dataclass(frozen=True)
class SubjectChip:
    href: str
    html: str


@dataclass(frozen=True)
class IaPreview:
    id: str
    url: str


@dataclass(frozen=True)
class SearchResultRow:
    """What one row of the search results needs, with every lookup already done."""

    doc: Any
    doc_type: str
    selected_ed: Any
    ocaid: str | None
    key: str
    book_url: str
    work_edition_url: str
    work_edition_all_url: str
    full_title: str
    full_work_title: str
    title_year: Any
    cover_url: str | None
    cover: str
    cover_w: int
    cover_h: int
    log: dict | None
    series: SeriesEdge | None
    author_data: list[dict] | None
    subjects: list[SubjectChip]
    chapters: list[Chapter]
    ia_previews: list[IaPreview]
    languages_display: str | None
    language_count: int
    ratings_count: int
    ratings_average: Any
    want_to_read_count: int
    shelf_button: Markup | None
    loan_status: LoanStatusData | None
    show_work_title: bool
    is_orphan: bool
    attrs: str
    blur: bool
    layout: str | None
    seq_index: int | None
    show_librarian_extras: bool
    extra: Markup | None
    extra_row: Markup | None
    decorations: Markup | None
    rating: Markup | None
    footer: Markup | None


def _html(value: Any) -> Markup | None:
    """Caller-provided HTML: Templetor results, Jinja output, or a plain string."""
    return Markup(str(value)) if value else None


def _series_edge(doc: Any, doc_type: str) -> SeriesEdge | None:
    if doc_type == "infogami_work":
        edge = doc.get_primary_series()
        if not edge:
            return None
        return SeriesEdge(edge["series"]["key"], edge["series"].get("name"), edge.get("position"))
    if doc_type.startswith("solr_"):
        if doc.get("series"):
            edge = doc["series"][0]
            return SeriesEdge(edge["series"]["key"], edge["series"].get("name"), edge.get("position"))
        if doc.get("series_key"):
            return SeriesEdge(doc["series_key"][0], doc["series_name"][0], doc["series_position"][0])
    return None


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
    return [
        {
            "name": a.get("name") or a.get("author", {}).get("name"),
            "url": a.get("url") or a.get("key") or a.get("author", {}).get("url") or a.get("author", {}).get("key"),
        }
        for a in authors
    ]


def _chapters(doc: Any, selected_ed: Any, highlighting: dict | None) -> list[Chapter]:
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
        rows.append(Chapter(before, parts[1], pagenum, f"https://archive.org/details/{ia_id}/page/{pagenum}" if is_link else None))
    return rows


def _language_name(lang: Any, user_lang: str) -> str:
    return get_language_name(lang.key if hasattr(lang, "key") else "/languages/" + lang, user_lang)


def build_search_result_row(  # noqa: PLR0913 - mirrors the template's interface
    doc: Any,
    *,
    decorations: Any = None,
    cta: bool = True,
    availability: dict | None = None,
    extra: Any = None,
    extra_row: Any = None,
    attrs: str = "",
    rating: Any = None,
    highlighting: dict | None = None,
    show_librarian_extras: bool = False,
    include_dropper: bool = False,
    blur: bool = False,
    footer: Any = None,
    seq_index: int | None = None,
    show_title_year: bool = False,
    reading_states: dict | None = None,
    layout: str | None = None,
    user: Any = _UNSET,
    book_provider: Any = None,
    redirect_to: str = "",
    debug: bool = False,
) -> SearchResultRow:
    if user is _UNSET:
        from openlibrary.accounts import get_current_user

        user = get_current_user()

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
    selected_ed["availability"] = selected_ed.get("availability", {}) or doc.get("availability", {}) or availability or {}
    ocaid = (selected_ed.get("ia") and selected_ed["ia"][0]) or selected_ed.get("ocaid")
    key = doc.get("key") or getattr(doc, "key", "")

    book_url = doc.url() if doc_type.startswith("infogami_") else f"{key}/{urlsafe(doc.get('title', '-'))}"

    if doc_type == "solr_edition":
        work_edition_url = f"{book_url}?edition=" + urlquote("key:" + selected_ed["key"])
    else:
        provider = book_provider or get_book_provider(doc)
        if provider and doc_type.endswith("_work"):
            work_edition_url = f"{book_url}?edition=" + urlquote(provider.get_best_identifier_slug(doc))
        else:
            work_edition_url = book_url

    work_edition_all_url = work_edition_url + ("&mode=all" if "?" in work_edition_url else "?mode=all")

    edition_work = doc["works"][0] if doc_type == "infogami_edition" and "works" in doc else None

    full_title = selected_ed.get("title", "") + (": " + selected_ed["subtitle"] if selected_ed.get("subtitle") else "")
    if doc_type == "infogami_edition" and edition_work:
        full_work_title = edition_work.get("title", "") + (": " + edition_work["subtitle"] if edition_work.get("subtitle") else "")
    else:
        full_work_title = doc.get("title", "") + (": " + doc["subtitle"] if doc.get("subtitle") else "")

    # Only data already on the record; never a second lookup.
    title_year = None
    if show_title_year:
        if doc_type.startswith("solr_"):
            title_year = doc.get("first_publish_year")
        elif doc_type == "infogami_edition":
            title_year = extract_year(selected_ed.get("publish_date") or "", int_only=False) or None
        elif doc_type == "infogami_work":
            title_year = extract_year(doc.get("first_publish_date") or "", int_only=False) or None

    shelf_button = None
    if include_dropper:
        button = shelf_button_for(doc, variant=("icon" if layout == "grid" else "split"), reading_states=reading_states)
        shelf_button = Markup(button) if button else None

    cover_url = get_cover_url(selected_ed)
    cover = cover_url or "/static/images/icons/avatar_book-sm.png"
    # width/height reserve layout space before the cover loads (CLS). Solr dimensions
    # describe cover_i, so use them only when that is the image shown.
    cover_w: int = 180
    cover_h: int = 270
    if cover_url:
        shows_cover_i = selected_ed.get("cover_i") and (f"/b/id/{selected_ed['cover_i']}-") in cover_url
        dims = (selected_ed.get("cover_width"), selected_ed.get("cover_height")) if shows_cover_i else (None, None)
        if dims[0] and dims[1]:
            cover_w, cover_h = int(dims[0]), int(dims[1])

    languages = doc.get("languages") or []
    language_count = len(languages) if languages and doc_type in ("infogami_work", "solr_work") else 0
    languages_display = None
    if language_count:
        user_lang = get_request_lang() or "en"
        languages_display = commify_list([_language_name(lang, user_lang) for lang in languages])

    loan_status = None
    if cta:
        loan_status = build_loan_status(
            selected_ed,
            user=user,
            book_provider=book_provider or get_book_provider(selected_ed),
            work_key=key,
            redirect_to=redirect_to,
            debug=debug,
        )

    return SearchResultRow(
        doc=doc,
        doc_type=doc_type,
        selected_ed=selected_ed,
        ocaid=ocaid,
        key=key,
        book_url=book_url,
        work_edition_url=work_edition_url,
        work_edition_all_url=work_edition_all_url,
        full_title=full_title,
        full_work_title=full_work_title,
        title_year=title_year,
        cover_url=cover_url,
        cover=cover,
        cover_w=cover_w,
        cover_h=cover_h,
        log=doc.get("log"),
        series=_series_edge(doc, doc_type),
        author_data=_author_data(doc, doc_type, edition_work),
        subjects=[
            SubjectChip(subject_name_to_key(entity_decode(subj.replace("<em>", "").replace("</em>", ""))), subj)
            for subj in (highlighting or {}).get("subject", [])
        ],
        chapters=_chapters(doc, selected_ed, highlighting),
        ia_previews=[IaPreview(ia, f"{book_url}?edition=ia:{urlquote(ia)}") for ia in (doc.get("ia") or [])[1:6]],
        languages_display=languages_display,
        language_count=language_count,
        ratings_count=doc.get("ratings_count") or 0,
        ratings_average=doc.get("ratings_average"),
        want_to_read_count=doc.get("want_to_read_count") or 0,
        shelf_button=shelf_button,
        loan_status=loan_status,
        show_work_title=doc_type == "solr_edition" or (doc_type == "infogami_edition" and edition_work is not None),
        is_orphan=(doc_type.startswith("solr_") and key.endswith("M")) or (doc_type == "infogami_edition" and not edition_work),
        attrs=attrs,
        blur=blur,
        layout=layout,
        seq_index=seq_index,
        show_librarian_extras=show_librarian_extras,
        extra=_html(extra),
        extra_row=_html(extra_row),
        decorations=_html(decorations),
        rating=_html(rating),
        footer=_html(footer),
    )


def render_search_result_row(doc: Any, **kwargs: Any) -> Markup:
    """Render one search-result row; `kwargs` are `build_search_result_row`'s.

    Includes the preview dialog once per response, as the Templetor wrapper did,
    using the request's `rendered_keys` (a ContextVar, safe on FastAPI).
    """
    row = build_search_result_row(doc, **kwargs)
    body = render_jinja_template(
        "SearchResultsWork.html.jinja",
        row=row,
        datestr=datestr,
        truncate=truncate,
        extract_year=extract_year,
        commify_list=commify_list,
        commify=commify,
        format_decimal=format_decimal,
        today=today,
        datetimestr_utc=datetimestr_utc,
        datetime_from_isoformat=datetime_from_isoformat,
        get_preserve_intent_attrs=get_preserve_intent_attrs,
        sanitize=sanitize,
        urlsafe=urlsafe,
    )
    if render_once("book-preview-floater"):
        body += render_jinja_template("BookPreviewFloater.html.jinja", render=True)
    return Markup(body)
