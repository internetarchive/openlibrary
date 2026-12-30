"""The helpers that translate stored values when shown. A value a helper misses would show in English."""

from datetime import datetime

import pytest

from openlibrary.accounts import model as accounts
from openlibrary.core import imports, waitinglist
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.plugins.upstream import addtag, recentchanges
from openlibrary.plugins.worksearch import results

SHELVES = [name.lower().replace("-", " ") for name in Bookshelves.PRESET_BOOKSHELVES]


@pytest.mark.parametrize(
    ("module", "label", "values"),
    [
        (accounts, accounts.account_status_label, ["active", "verified", "pending", "blocked", "unknown"]),
        (addtag, addtag.tag_type_label, addtag.TAG_TYPES),
        (imports, imports.import_status_label, imports.IMPORT_ITEM_STATUSES),
        (recentchanges, recentchanges.change_kind_label, ["add-book", "add-cover", "edit-book", "lists", "merge-authors", "merge-works", "undo"]),
        (results, lambda shelf: results.FeedEntry("reader", shelf, datetime(2026, 1, 1)).shelf_label, SHELVES),
        (waitinglist, waitinglist.waiting_loan_status_label, ["waiting", "available"]),
    ],
    ids=["account status", "tag type", "import status", "change kind", "shelf", "waiting loan"],
)
def test_every_known_value_is_translated(module, label, values, monkeypatch):
    monkeypatch.setattr(module, "_", lambda text: f"[{text}]")
    assert [value for value in values if not label(value).startswith("[")] == []


def test_an_unknown_value_is_shown_as_it_is():
    assert accounts.account_status_label("other") == "other"
    assert recentchanges.change_kind_label("bulk-edit_tags") == "Bulk Edit Tags"
