"""Data builder for EditionSortRow.html.jinja / editions table rows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from openlibrary.plugins.upstream.loan_status import LoanStatus
from openlibrary.plugins.upstream.utils import get_language_name
from openlibrary.utils.isbn import isbn_13_to_isbn_10

if TYPE_CHECKING:
    from openlibrary.accounts.model import User

_DEFAULT_COVER_URL = "/static/images/icons/avatar_book-sm.png"


def _availability_sort_key(availability: dict[str, Any], *, render_first: bool) -> str:
    if render_first:
        return "aaaa"
    status = availability.get("status") if availability else None
    if not availability or (status == "error" and not availability.get("is_previewable")):
        return "zzzz"
    if status == "open":
        return "bbbb"
    if status == "borrow_available":
        return "cccc"
    if status == "borrow_unavailable":
        return "dddd"
    return "eeee"


@dataclass(frozen=True)
class EditionRow:
    """Precomputed display and sorting fields for a single editions-table row."""

    key: str
    url: str
    cover_url: str
    title: str
    subtitle: str
    publish_date: str
    publishers: tuple[str, ...]
    physical_format: str
    languages: tuple[str, ...]
    translators: tuple[str, ...]
    edition_name: str
    filter_isbns: str
    edition_sort_key: str
    availability_class: str
    active: bool
    is_selected: bool
    loan_status: LoanStatus
    redirect_to: str = ""

    @classmethod
    def build(
        cls,
        book: Any,
        *,
        edition_sort_key: str,
        render_first: bool = False,
        lending_state: str | None = None,
        is_selected: bool = False,
        user: User | None = None,
        user_lang: str = "en",
        redirect_to: str = "",
    ) -> EditionRow:
        """Collect all edition display attributes, availability class, and CTA state."""
        availability = book.get("availability") or {}
        isbn_13 = book.get_isbn13()
        isbn_10 = (isbn_13 and isbn_13_to_isbn_10(isbn_13)) or book.get_isbn10()
        isbn_values = [
            isbn
            for isbn in [
                *list(book.get("isbn_10") or ()),
                *list(book.get("isbn_13") or ()),
                isbn_10,
                isbn_13,
            ]
            if isbn
        ]

        languages = tuple(
            name
            for lang in (book.languages or ())
            if (lang_key := getattr(lang, "key", None) or (lang if isinstance(lang, str) else None)) and (name := get_language_name(lang_key, user_lang))
        )
        translators = tuple(
            name for contributor in (book.get("contributors") or ()) if contributor.get("role") == "Translator" and (name := contributor.get("name"))
        )

        availability_class = _availability_sort_key(availability, render_first=render_first)
        loan_status = LoanStatus.build(
            book,
            is_book_page=render_first,
            check_loan_status=render_first,
            lending_state=lending_state,
            user=user,
        )

        return cls(
            key=book.key or "",
            url=book.url(),
            cover_url=book.get_cover_url("S") or _DEFAULT_COVER_URL,
            title=book.title or "",
            subtitle=book.subtitle or "",
            publish_date=book.publish_date or "",
            publishers=tuple(book.publishers or ()),
            physical_format=(book.physical_format or "").replace("[", "").replace("]", ""),
            languages=languages,
            translators=translators,
            edition_name=book.edition_name or "",
            filter_isbns=" ".join(isbn_values),
            edition_sort_key=edition_sort_key,
            availability_class=availability_class,
            active=availability_class != "zzzz",
            is_selected=is_selected,
            loan_status=loan_status,
            redirect_to=redirect_to,
        )


def build_edition_rows(
    editions: list[Any],
    *,
    offset: int = 0,
    total_count: int | None = None,
    selected_edition_key: str | None = None,
    lending_state: str | None = None,
    user: User | None = None,
    user_lang: str = "en",
    redirect_to: str = "",
) -> list[EditionRow]:
    """Build EditionRow objects for a slice of hydrated editions."""
    count = total_count if total_count is not None else offset + len(editions)
    index_padding = len(str(max(1, count)))
    rows: list[EditionRow] = []
    for idx, book in enumerate(editions):
        is_selected = bool(selected_edition_key and book.key == selected_edition_key)
        rows.append(
            EditionRow.build(
                book,
                edition_sort_key=str(offset + idx + 1).zfill(index_padding),
                render_first=is_selected,
                lending_state=lending_state if is_selected else None,
                is_selected=is_selected,
                user=user,
                user_lang=user_lang,
                redirect_to=redirect_to,
            )
        )
    return rows
