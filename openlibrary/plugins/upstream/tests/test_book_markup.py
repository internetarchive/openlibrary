import json
from decimal import Decimal

import web

from infogami.infobase.client import nothing
from openlibrary.plugins.upstream import book_markup

URL = "https://openlibrary.org/books/OL1M/Emma"


class FakeBook(web.storage):
    def get_authors(self):
        return self.authors

    def get_cover_url(self, size):
        return self.cover and f"//covers.openlibrary.org/b/id/{self.cover}-{size}.jpg"

    def get_rating_stats(self):
        return self.rating


AUSTEN = web.storage(key="/authors/OL1A", name="Jane Austen")


def make_work(**fields):
    defaults = {"title": "Emma", "authors": [AUSTEN], "cover": 1, "rating": None, "description": "", "first_publish_year": 1815}
    return FakeBook(key="/works/OL1W", **{**defaults, **fields})


def make_edition(**fields):
    defaults = {"title": "Emma", "authors": [], "cover": 2, "description": "", "publish_date": "May 2003", "publishers": ["Penguin"]}
    return FakeBook(key="/books/OL1M", **{**defaults, "isbn_13": [], "isbn_10": [], "languages": [], "number_of_pages": None, **fields})


def test_edition_page():
    work = make_work(description="A *matchmaker* learns.", rating={"avg_rating": Decimal("4.1"), "num_ratings": 105})
    edition = make_edition(isbn_13=["9780141439587"], languages=[web.storage(key="/languages/eng", name="English")], number_of_pages=474)
    markup = book_markup.build(work, edition, URL)

    assert markup.title == "Emma (1815) by Jane Austen"
    assert markup.description == "A matchmaker learns."
    assert markup.open_graph == {
        "og:title": "Emma (1815) by Jane Austen | Open Library",
        "og:type": "books.book",
        "og:image": "https://covers.openlibrary.org/b/id/2-L.jpg",
        "og:url": URL,
        "og:site_name": "Open Library",
        "og:description": "A matchmaker learns.",
    }
    assert markup.structured_data == {
        "@context": "https://schema.org",
        "@type": "Book",
        "url": URL,
        "name": "Emma",
        "author": [{"@type": "Person", "name": "Jane Austen", "url": "https://openlibrary.org/authors/OL1A"}],
        "description": "A matchmaker learns.",
        "image": "https://covers.openlibrary.org/b/id/2-L.jpg",
        "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.1, "ratingCount": 105},
        "exampleOfWork": {"@type": "Book", "@id": "https://openlibrary.org/works/OL1W"},
        "isbn": ["9780141439587"],
        "datePublished": "May 2003",
        "publisher": [{"@type": "Organization", "name": "Penguin"}],
        "inLanguage": ["English"],
        "numberOfPages": 474,
    }


def test_work_page_claims_nothing_about_an_edition():
    data = book_markup.build(make_work(), None, URL).structured_data
    assert set(data) == {"@context", "@type", "url", "name", "author", "image"}


def test_structured_data_is_json():
    # Postgres averages are Decimals, and infogami returns Nothing for a field a record lacks.
    work = make_work(rating={"avg_rating": Decimal("4.1"), "num_ratings": 105}, title=nothing, authors=[web.storage(key="/authors/OL2A", name=nothing)])
    edition = make_edition(
        title=nothing, publish_date=nothing, publishers=nothing, languages=[web.storage(key="/languages/und", name=nothing)], number_of_pages=nothing
    )
    data = book_markup.build(work, edition, URL).structured_data
    assert json.loads(json.dumps(data)) == data
    assert "author" not in data


def test_sparse_record():
    markup = book_markup.build(
        make_work(authors=[], cover=None, first_publish_year=None), make_edition(cover=None, languages=[web.storage(key="/languages/spa", name="Spanish")]), URL
    )
    assert markup.title == "Emma (2003)"
    assert markup.description == "Edition published in 2003 by Penguin · Spanish"
    assert markup.open_graph["og:image"] == book_markup.DEFAULT_COVER
    assert "image" not in markup.structured_data
    assert "author" not in markup.structured_data
