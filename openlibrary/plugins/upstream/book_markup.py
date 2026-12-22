"""How the prototype book page (BookPageNext) describes its book to search engines and link previews.

The page is drawn in the browser, so the server sends this beside it: the title,
the Open Graph tags and a schema.org Book. They carry what the current book page
spreads through its HTML (type/edition/view.html).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

from openlibrary.core.helpers import extract_year
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import item_image, markdown_excerpt

DEFAULT_COVER = "https://openlibrary.org/static/images/icons/avatar_book-sm.png"


@dataclass(frozen=True, slots=True)
class BookMarkup:
    # e.g. "East of Eden (1952) by John Steinbeck"
    title: str
    description: str
    open_graph: dict[str, str]
    # A schema.org Book, for a JSON-LD script
    structured_data: dict[str, Any]


def build(work: Any, edition: Any | None, url: str) -> BookMarkup:
    """
    :param edition: the edition whose own page this is; None on a work's page.
    :param url: the page's canonical URL.
    """
    book = edition or work
    authors = [author for author in work.get_authors() or (edition.get_authors() if edition else []) if author.name]
    title = _page_title(book.title or work.title or "", work, edition, authors)
    description = _description(work, edition)
    cover = book.get_cover_url("L")
    return BookMarkup(
        title=title,
        description=description,
        open_graph={
            "og:title": _("%(page_title)s | Open Library", page_title=title),
            "og:type": "books.book",
            "og:image": item_image(cover, default=DEFAULT_COVER) or DEFAULT_COVER,
            "og:url": url,
            "og:site_name": "Open Library",
            "og:description": description,
        },
        structured_data=_structured_data(work, edition, url, authors, description, item_image(cover)),
    )


def _page_title(name: str, work: Any, edition: Any | None, authors: list) -> str:
    year = work.first_publish_year or (edition and extract_year(edition.publish_date or ""))
    parts = [name, f"({year})" if year else "", f"by {authors[0].name}" if authors else ""]
    return " ".join(part for part in parts if part)


def _description(work: Any, edition: Any | None) -> str:
    """The book's blurb, else when and by whom this edition was published."""
    if blurb := (edition and edition.description) or work.description:
        return markdown_excerpt(blurb)
    if not edition:
        return ""
    year = extract_year(edition.publish_date or "")
    publishers = ", ".join(edition.publishers or [])
    if year and publishers:
        published = _("Edition published in %(year)s by %(publishers)s", year=year, publishers=publishers)
    elif year:
        published = _("Edition published in %(year)s", year=year)
    else:
        published = _("Edition published by %(publishers)s", publishers=publishers) if publishers else ""
    # Language only matters to a reader when it isn't English.
    languages = ", ".join(language.name for language in edition.languages or [] if language.name and language.key != "/languages/eng")
    return " · ".join(part for part in (published, languages) if part)


def _structured_data(work: Any, edition: Any | None, url: str, authors: list, description: str, image: str | None) -> dict[str, Any]:
    book = edition or work
    data: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Book",
        "url": url,
        "name": book.title or work.title,
        "author": [{"@type": "Person", "name": author.name, "url": urljoin(url, author.key)} for author in authors],
        "description": description,
        "image": image,
    }
    if rating := work.get_rating_stats():
        data["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": float(rating["avg_rating"]), "ratingCount": rating["num_ratings"]}
    if edition:
        data |= {
            "exampleOfWork": {"@type": "Book", "@id": urljoin(url, work.key)},
            "isbn": [*(edition.isbn_13 or []), *(edition.isbn_10 or [])],
            "datePublished": edition.publish_date,
            "publisher": [{"@type": "Organization", "name": name} for name in edition.publishers or []],
            "inLanguage": [language.name for language in edition.languages or [] if language.name],
            "numberOfPages": edition.number_of_pages,
        }
    return {name: value for name, value in data.items() if value}
