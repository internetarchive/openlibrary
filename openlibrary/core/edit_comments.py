"""Edit comments that Open Library writes itself.

Save them in English, never through ``_()``: everyone sees them, so ``edit_comment_label`` translates them when shown.
"""

import re

from openlibrary.i18n import gettext as _

ADDED_BOOK = "Added new book."

# The English label of each field guide (openlibrary.contribute.field_guides) whose answers are saved with a comment.
FIELD_NAMES = {
    "number_of_pages": "Page count",
    "languages": "Language",
    "literary_forms": "Literary form",
    "genres": "Genres",
    "publishers": "Publisher",
    "publish_date": "Publish date",
    "isbn": "ISBN",
    "lccn": "Library of Congress number (LCCN)",
    "oclc_numbers": "OCLC/WorldCat number",
}


def filled_in_comment(fields: list[str], from_book_page: bool = False) -> str:
    names = " and ".join(FIELD_NAMES[f] for f in fields)
    return f"Filled in {names} from {'the book page' if from_book_page else 'Open Library Tasks'}"


def _fixed_comments() -> dict[str, str]:
    return {
        ADDED_BOOK: _("Added new book."),
        "Added new cover": _("Added new cover"),
        "Added new photo": _("Added new photo"),
        "Bulk tagging works": _("Bulk tagging works"),
        "Created new list.": _("Created new list."),
        "Delete spam": _("Delete spam"),
        "Deleted list.": _("Deleted list."),
        "New Author": _("New Author"),
        "New Tag": _("New Tag"),
        "Revert": _("Revert"),
        "Reverted Spam": _("Reverted Spam"),
        "Update covers": _("Update covers"),
        "Update photos": _("Update photos"),
        "Updated edit policy.": _("Updated edit policy."),
        "Updated list.": _("Updated list."),
        "import existing book": _("import existing book"),
        "import new book": _("import new book"),
        "merge authors": _("merge authors"),
        "overwrite existing edition": _("overwrite existing edition"),
        "updated blocked IPs": _("updated blocked IPs"),
    }


def _field_labels() -> dict[str, str]:
    """The names in the comments above, translated."""
    return {
        "Page count": _("Page count"),
        "Language": _("Language"),
        "Literary form": _("Literary form"),
        "Genres": _("Genres"),
        "Literary form and Genres": _("%(first)s and %(second)s", first=_("Literary form"), second=_("Genres")),
        "Publisher": _("Publisher"),
        "Publish date": _("Publish date"),
        "ISBN": _("ISBN"),
        "Library of Congress number (LCCN)": _("Library of Congress number (LCCN)"),
        "OCLC/WorldCat number": _("OCLC/WorldCat number"),
    }


def edit_comment_label(comment: str | None) -> str:
    """``comment`` in the reader's language if Open Library wrote it; what a person wrote comes back unchanged."""
    if not comment:
        return ""
    # Only the first "undo " is translated: people can type any number of them.
    if comment.startswith("undo "):
        return _("undo %(comment)s", comment=_label(comment.removeprefix("undo ")))
    return _label(comment)


def _label(comment: str) -> str:
    if label := _fixed_comments().get(comment):
        return label
    if m := re.fullmatch(r"(?:Filled in|Undid filling in) (.+?)( from the book page| from Open Library Tasks|)", comment):
        if not (field := _field_labels().get(m[1])):
            return comment
        if comment.startswith("Undid"):
            return comment if m[2] else _("Undid filling in %(field)s", field=field)
        if m[2] == " from the book page":
            return _("Filled in %(field)s from the book page", field=field)
        return _("Filled in %(field)s from Open Library Tasks", field=field) if m[2] else comment
    if m := re.fullmatch(r"revert(?:ed)? to revision (\d+)", comment):
        return _("reverted to revision %(revision)s", revision=m[1])
    if m := re.fullmatch(r"Added an (ISBN 1[03]) identifier\.", comment):
        return _("Added an %(name)s identifier.", name=m[1])
    return comment
