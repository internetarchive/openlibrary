import os
import sys
from datetime import datetime
from unittest import mock

import pytest
import web

from openlibrary.accounts.model import create_link_doc
from openlibrary.core.lists.model import register_models
from openlibrary.plugins.upstream.utils import is_safe_redirect

from .. import account


def open_test_data(filename):
    """Returns a file handle to file with specified filename inside test_data directory."""
    root = os.path.dirname(__file__)
    fullpath = os.path.join(root, "test_data", filename)
    return open(fullpath, mode="rb")


def test_create_list_doc(wildcard):
    key = "account/foo/verify"
    username = "foo"
    email = "foo@example.com"

    doc = create_link_doc(key, username, email)

    assert doc == {
        "_key": key,
        "_rev": None,
        "type": "account-link",
        "username": username,
        "email": email,
        "code": wildcard,
        "created_on": wildcard,
        "expires_on": wildcard,
    }


@pytest.mark.parametrize(
    ("redirect", "expected"),
    [
        ("/account/books", True),
        ("/account/login", True),
        ("/books", True),
        ("https://evil.example/path", False),
        ("//evil.example/path", False),
        ("/\\evil.example/path", False),
        ("\\evil.example/path", False),
        ("javascript:alert(1)", False),
        ("", False),
    ],
)
def test_is_safe_redirect(redirect, expected):
    assert is_safe_redirect(redirect) is expected


class TestGoodReadsImport:
    def setup_method(self, method):
        with open_test_data("goodreads_library_export.csv") as reader:
            self.csv_data = reader.read()

        self.expected_books = {
            "0142402494": {
                "Additional Authors": "Florence Lamborn, Louis S. Glanzman",
                "Author": "Astrid Lindgren",
                "Author l-f": "Lindgren, Astrid",
                "Average Rating": "4.13",
                "BCID": "",
                "Binding": "Mass Market Paperback",
                "Book Id": "19302",
                "Bookshelves": "to-read",
                "Bookshelves with positions": "to-read (#2)",
                "Condition": "",
                "Condition Description": "",
                "Date Added": "2020/12/13",
                "Date Read": "",
                "Exclusive Shelf": "to-read",
                "ISBN": "0142402494",
                "ISBN13": "9780142402498",
                "My Rating": "0",
                "My Review": "",
                "Number of Pages": "160",
                "Original Publication Year": "1945",
                "Original Purchase Date": "",
                "Original Purchase Location": "",
                "Owned Copies": "0",
                "Private Notes": "",
                "Publisher": "Puffin Books",
                "Read Count": "0",
                "Recommended By": "",
                "Recommended For": "",
                "Spoiler": "",
                "Title": "Pippi Longstocking (Pippi Långstrump, #1)",
                "Year Published": "2005",
            },
            "0735214484": {
                "Additional Authors": "",
                "Author": "David   Epstein",
                "Author l-f": "Epstein, David",
                "Average Rating": "4.16",
                "BCID": "",
                "Binding": "Hardcover",
                "Book Id": "41795733",
                "Bookshelves": "to-read",
                "Bookshelves with positions": "to-read (#1)",
                "Condition": "",
                "Condition Description": "",
                "Date Added": "2020/12/13",
                "Date Read": "",
                "Exclusive Shelf": "to-read",
                "ISBN": "0735214484",
                "ISBN13": "9780735214484",
                "My Rating": "0",
                "My Review": "",
                "Number of Pages": "352",
                "Original Publication Year": "2019",
                "Original Purchase Date": "",
                "Original Purchase Location": "",
                "Owned Copies": "0",
                "Private Notes": "",
                "Publisher": "Riverhead Books",
                "Read Count": "0",
                "Recommended By": "",
                "Recommended For": "",
                "Spoiler": "",
                "Title": "Range: Why Generalists Triumph in a Specialized World",
                "Year Published": "2019",
            },
        }

        self.expected_books_wo_isbns = {
            "99999999999": {
                "Additional Authors": "",
                "Author": "AuthorWith NoISBN",
                "Author l-f": "NoISBN, AuthorWith",
                "Average Rating": "4.16",
                "BCID": "",
                "Binding": "Hardcover",
                "Book Id": "99999999999",
                "Bookshelves": "to-read",
                "Bookshelves with positions": "to-read (#1)",
                "Condition": "",
                "Condition Description": "",
                "Date Added": "2020/12/13",
                "Date Read": "",
                "Exclusive Shelf": "to-read",
                "ISBN": "",
                "ISBN13": "",
                "My Rating": "0",
                "My Review": "",
                "Number of Pages": "352",
                "Original Publication Year": "2019",
                "Original Purchase Date": "",
                "Original Purchase Location": "",
                "Owned Copies": "0",
                "Private Notes": "",
                "Publisher": "Test Publisher",
                "Read Count": "0",
                "Recommended By": "",
                "Recommended For": "",
                "Spoiler": "",
                "Title": "Test Book Title With No ISBN",
                "Year Published": "2019",
            }
        }

    @pytest.mark.skipif(sys.version_info < (3, 0), reason="Python2's csv module doesn't support Unicode")
    def test_process_goodreads_csv_with_utf8(self):
        books, books_wo_isbns = account.process_goodreads_csv(web.storage({"csv": self.csv_data.decode("utf-8")}))
        assert books == self.expected_books
        assert books_wo_isbns == self.expected_books_wo_isbns

    def test_process_goodreads_csv_with_bytes(self):
        books, books_wo_isbns = account.process_goodreads_csv(web.storage({"csv": self.csv_data}))
        assert books == self.expected_books
        assert books_wo_isbns == self.expected_books_wo_isbns

    def test_process_goodreads_csv_rejects_missing_upload(self):
        with pytest.raises(account.GoodreadsCSVError):
            account.process_goodreads_csv(web.storage({"csv": {}}))

    @pytest.mark.parametrize("csv_data", ["", "Title,Author\nA book,An author\n"])
    def test_process_goodreads_csv_rejects_empty_or_incompatible_csv(self, csv_data):
        with pytest.raises(account.GoodreadsCSVError):
            account.process_goodreads_csv(web.storage({"csv": csv_data}))

    def test_process_goodreads_csv_rejects_rows_missing_columns(self):
        csv_data = "ISBN,ISBN13,Book Id\n12345\n"
        with pytest.raises(account.GoodreadsCSVError):
            account.process_goodreads_csv(web.storage({"csv": csv_data}))

    def test_process_goodreads_csv_rejects_oversized_upload_before_reading(self):
        class OversizedUpload:
            size = account.MAX_GOODREADS_CSV_SIZE + 1

            @property
            def value(self):
                pytest.fail("Oversized upload should be rejected before reading its content")

        with pytest.raises(account.GoodreadsCSVError):
            account.process_goodreads_csv(web.storage({"csv": OversizedUpload()}))



def test_book_note_export_leaves_edition_blank_for_work_level_notes():
    notes = [
        web.storage(work_id=1, edition_id=edition_id, notes="A note", created=datetime(2026, 1, 1)) for edition_id in (2, account.Booknotes.NULL_EDITION_VALUE)
    ]
    with (
        mock.patch.object(account.accounts, "get_current_user", return_value=mock.Mock(key="/people/tester")),
        mock.patch.object(account.Booknotes, "select_all_by_username", return_value=notes),
    ):
        rows = account.BookNoteExport().get_data()

    assert [row["Edition ID"] for row in rows] == ["OL2M", ""]


def test_list_export_includes_entries_with_notes(mock_site):
    register_models()
    seeds = [{"key": "/works/OL1W"}, {"thing": {"key": "/works/OL2W"}, "notes": "Read this first"}, "subject:cheese"]
    for key in ("/works/OL1W", "/works/OL2W"):
        mock_site.save({"key": key, "type": {"key": "/type/work"}, "title": "A work"})
    mock_site.save({"key": "/people/tester/lists/OL1L", "type": {"key": "/type/list"}, "name": "A list", "seeds": seeds})
    user = mock.Mock(key="/people/tester")
    user.get_lists.return_value = [mock_site.get("/people/tester/lists/OL1L")]

    with mock.patch.object(account.accounts, "get_current_user", return_value=user):
        rows = account.ListExport().get_data()

    assert [row["Entry"] for row in rows] == ["/works/OL1W", "/works/OL2W", "subject:cheese"]
