"""Edit comments that Open Library writes itself. They are stored in English and translated when shown."""

import re

from openlibrary.i18n import gettext as _


def _fixed_comments() -> dict[str, str]:
    return {
        "Added new book.": _("Added new book."),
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
    """The names Open Library Tasks gives fields in its comments."""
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
    if m := re.fullmatch(r"Added an (\S+) identifier\.", comment):
        return _("Added an %(name)s identifier.", name=m[1])
    if comment.startswith("undo "):
        return _("undo %(comment)s", comment=edit_comment_label(comment.removeprefix("undo ")))
    return comment
