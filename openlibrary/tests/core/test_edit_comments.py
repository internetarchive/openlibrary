import pytest

from openlibrary.core import edit_comments
from openlibrary.core.edit_comments import edit_comment_label

WRITTEN_BY_OPEN_LIBRARY = [
    *edit_comments._fixed_comments(),
    "Filled in Page count from Open Library Tasks",
    "Filled in Literary form and Genres from Open Library Tasks",
    "Filled in Publisher from the book page",
    "Undid filling in ISBN",
    "reverted to revision 3",
    "Added an isbn_13 identifier.",
    "undo Update covers",
]
WRITTEN_BY_PEOPLE = ["Counted the pages in my copy", "Filled in the gaps", "undo", "revert to revision", "/b/id/1-S.jpg"]


@pytest.fixture
def translated(monkeypatch):
    monkeypatch.setattr(edit_comments, "_", lambda text, **kwargs: f"[{text}]" % kwargs)


@pytest.mark.parametrize("comment", WRITTEN_BY_OPEN_LIBRARY)
def test_english_is_unchanged(comment, request_context_fixture):
    request_context_fixture(lang="en")
    assert edit_comment_label(comment) == comment


@pytest.mark.parametrize("comment", WRITTEN_BY_OPEN_LIBRARY)
def test_own_comments_are_translated(comment, translated):
    assert edit_comment_label(comment).startswith("[")


@pytest.mark.parametrize("comment", WRITTEN_BY_PEOPLE)
def test_peoples_comments_are_left_alone(comment, translated):
    assert edit_comment_label(comment) == comment


def test_field_names_are_translated(translated):
    assert edit_comment_label("Filled in Page count from Open Library Tasks") == "[Filled in [Page count] from Open Library Tasks]"


def test_no_comment():
    assert edit_comment_label(None) == ""
