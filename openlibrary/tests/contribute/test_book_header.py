import json

from openlibrary.contribute import initiatives, supply
from openlibrary.contribute.rows import dump_book, dump_rows
from openlibrary.plugins.openlibrary.contribute import build_author_header, build_book_header, build_task_rows


def test_a_book_missing_its_isbn_title_and_work_still_serializes(mock_site):
    mock_site.save({"key": "/books/OL1M", "type": {"key": "/type/edition"}})
    header = build_book_header(mock_site.get("/books/OL1M"))
    assert json.loads(json.dumps(header)) == header
    assert (header["title"], header["isbn13"], header["cover_url"], header["edition_count"]) == ("", None, None, 1)


def save_book(mock_site):
    mock_site.save({"key": "/authors/OL1A", "type": {"key": "/type/author"}, "name": "An Author"})
    mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "A Book", "authors": [{"author": {"key": "/authors/OL1A"}}]})
    mock_site.save(
        {
            "key": "/books/OL1M",
            "type": {"key": "/type/edition"},
            "title": "A Book",
            "works": [{"key": "/works/OL1W"}],
            "publishers": ["A Publisher"],
            "publish_date": "2001",
            "isbn_13": ["9780140328721"],
        }
    )
    return mock_site.get("/books/OL1M")


def test_the_built_header_fits_the_card_model(mock_site):
    header = build_book_header(save_book(mock_site), readers=120)
    dumped = dump_book(header)
    assert dumped == {k: header[k] for k in dumped}
    assert (dumped["title"], dumped["authors"], dumped["isbn13"], dumped["readers"]) == ("A Book", "An Author", "9780140328721", 120)


def test_an_author_fits_the_card_model_with_their_dates_as_the_byline(mock_site):
    mock_site.save({"key": "/authors/OL1A", "type": {"key": "/type/author"}, "name": "An Author", "birth_date": "1903", "death_date": "1950"})
    mock_site.save({"key": "/authors/OL2A", "type": {"key": "/type/author"}, "birth_date": "12 May 1820"})
    header = build_author_header(mock_site.get("/authors/OL1A"), readers=40)
    dumped = dump_book(header)
    assert dumped == {k: header[k] for k in dumped}
    assert (dumped["kind"], dumped["title"], dumped["authors"], dumped["cover_url"], dumped["edit_url"]) == (
        "author",
        "An Author",
        "1903 - 1950",
        None,
        "/authors/OL1A/An_Author/edit",
    )
    assert build_author_header(mock_site.get("/authors/OL2A"))["authors"] == "Born 12 May 1820"


def test_the_built_rows_fit_the_card_models_without_their_weights(mock_site, monkeypatch):
    edition = save_book(mock_site)
    monkeypatch.setattr(supply, "candidates", lambda initiative, fields: iter([supply.Candidate(edition, readers=120)]))
    rows = build_task_rows("", initiatives.MOST_READ, fields=("covers", "languages"))
    [row] = dump_rows(rows)
    assert row["book"] == dump_book(rows[0]["book"])
    assert [t["field"] for t in row["tasks"]] == ["covers", "languages"]
    assert all("weight" in t for t in rows[0]["tasks"])
    assert all("weight" not in t for t in row["tasks"])
