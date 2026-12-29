import pytest

from openlibrary.core.source_records import get_source_html, get_source_record


@pytest.mark.parametrize(
    ("record_id", "source_name", "source_url"),
    [
        ("ia:isbn_9781555531799", "Internet Archive", "//archive.org/details/isbn_9781555531799"),
        ("promise:bwb_daily_pallets_2021-05-13", "Promise Item", "https://archive.org/details/bwb_daily_pallets_2021-05-13"),
        ("amazon:0803226616", "amazon.com", "https://www.amazon.com/?tag=internetarchi-20"),
        ("bwb:9780803226616", "Better World Books", "https://www.betterworldbooks.com/"),
        ("google_books:9780803226616", "Google Books", "https://books.google.com/"),
        ("idb:9780803226616", "ISBNdb", "https://isbndb.com/"),
        ("osp:9780803226616", "ISBNdb", "https://isbndb.com/"),
        ("openalex:W2741809807", "OpenAlex", "https://openalex.org/W2741809807"),
        ("marc_loc_2016/BooksAll.2016.part21.utf8:30354813:779", "Library of Congress", "//archive.org/details/marc_loc_2016"),
        ("SanFranPL03/SanFranPL03.out:1234:567", "San Francisco Public Library", "//archive.org/details/SanFranPL03"),
        ("some_new_collection/records.mrc:0:500", "some_new_collection", "//archive.org/details/some_new_collection"),
    ],
)
def test_get_source_record(record_id, source_name, source_url):
    record = get_source_record(record_id)
    assert record.id == record_id
    assert record.url == "/show-records/" + record_id
    assert record.source_name == source_name
    assert record.source_url == source_url


@pytest.mark.parametrize(
    ("record_id", "expected"),
    [
        (
            "marc:marc_loc_2016/BooksAll.2016.part21.utf8:30354813:779",
            (
                '<a href="//archive.org/details/marc_loc_2016">Library of Congress</a> '
                '<a href="/show-records/marc_loc_2016/BooksAll.2016.part21.utf8:30354813:779" rel="nofollow">MARC record</a>'
            ),
        ),
        (
            "ia:isbn_9781555531799",
            (
                '<a href="//archive.org/details/isbn_9781555531799">Internet Archive</a> '
                '<a href="/show-records/ia:isbn_9781555531799" rel="nofollow">item record</a>'
            ),
        ),
        (
            "bwb:9780803226616",
            '<a href="https://www.betterworldbooks.com/">Better World Books</a> <a href="/show-records/bwb:9780803226616" rel="nofollow">record</a>',
        ),
        ("idb:9780803226616", '<a href="https://isbndb.com/">ISBNdb</a>'),
        ("openalex:W2741809807", '<a href="https://openalex.org/W2741809807">OpenAlex</a>'),
        ("promise:bwb_daily_pallets_2021-05-13", '<a href="https://archive.org/details/bwb_daily_pallets_2021-05-13">Promise Item</a>'),
    ],
)
def test_get_source_html(record_id, expected):
    assert str(get_source_html(record_id)) == expected


def test_get_source_html_escapes_the_record_id():
    html = str(get_source_html('ia:x"><img src=y>'))
    assert "<img" not in html
    assert 'href="/show-records/ia:x&#34;&gt;&lt;img src=y&gt;"' in html
