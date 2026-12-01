"""Translated labels for ``<ol-shelf-button>`` and ``<ol-shelf-actions>``, built for client-side fill.

Rendered once per page by ``shell/base.html.jinja`` and handed out by
``book-state.js``. Keys and English strings must match ``DEFAULT_LABELS`` in
``OlShelfButton.js`` and ``OlShelfActions.js``, and ``NOTICE_LABELS`` in
``book-state.js``. A plural set carries one form per CLDR category; the
component picks by count. Built in Python for the same reason as
``search_modal.py``: the ``%(name)s`` placeholders must reach the browser intact.
"""

from typing import Any

from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext


def build_shelf_button_labels() -> dict[str, Any]:
    return {
        # OlShelfButton.js
        "save": _("Save %(title)s to your reading log"),
        "saved": _("%(title)s is on your reading log"),
        "shelfToggle": _("%(shelf)s: %(title)s"),
        "shelfMenu": _("More options for %(title)s"),
        "addToListFor": _("Add %(title)s to a list"),
        # OlShelfActions.js
        "actionsFor": _("Actions for %(title)s"),
        "readingLog": _("Reading log"),
        "wantToRead": _("Want to Read"),
        "currentlyReading": _("Currently Reading"),
        "alreadyRead": _("Already Read"),
        "stoppedReading": _("Stopped Reading"),
        "owned": _("I own this book"),
        "ownedAdded": _("Marked as owned"),
        "ownedRemoved": _("Removed from owned"),
        "ownNeedsEdition": _("Choose an edition to mark this book as owned"),
        "addedToShelf": _("Added to %(shelf)s"),
        "removedFromShelf": _("Removed from shelf"),
        "rated": _("Rated %(rating)s of 5"),
        "ratingCleared": _("Rating cleared"),
        "dateSaved": _("Finished %(date)s"),
        "dateRemoved": _("Date removed"),
        "rateThisBook": _("Rate this book"),
        "rateStar": _("Rate %(rating)s of 5"),
        "clearRating": _("Clear rating"),
        "addToList": _("Add to list"),
        "back": _("Back"),
        "createList": _("Create a list"),
        "listName": _("List name"),
        "create": _("Create"),
        "filterLists": _("Filter lists…"),
        "createFirstList": _("Create your first list"),
        "noMatchingLists": _("No lists match."),
        "loadingLists": _("Loading lists…"),
        "itemsInList": {
            "one": ungettext("%(count)s item", "%(count)s items", 1),
            "two": ungettext("%(count)s item", "%(count)s items", 2),
            "few": ungettext("%(count)s item", "%(count)s items", 3),
            "many": ungettext("%(count)s item", "%(count)s items", 11),
            "other": ungettext("%(count)s item", "%(count)s items", 100),
        },
        # Shown beside a list that already holds this book as something else: other
        # editions of it, or the book with no edition named. Ticking the row adds
        # this edition alongside, so the label is what makes that deliberate, and
        # it stays afterwards as the count of copies of the book on that list.
        "otherEditions": {
            "one": ungettext("%(count)s other edition", "%(count)s other editions", 1),
            "two": ungettext("%(count)s other edition", "%(count)s other editions", 2),
            "few": ungettext("%(count)s other edition", "%(count)s other editions", 3),
            "many": ungettext("%(count)s other edition", "%(count)s other editions", 11),
            "other": ungettext("%(count)s other edition", "%(count)s other editions", 100),
        },
        "alreadyOnList": _("Already on this list"),
        "onLists": {
            "one": ungettext("On %(count)s list", "On %(count)s lists", 1),
            "two": ungettext("On %(count)s list", "On %(count)s lists", 2),
            "few": ungettext("On %(count)s list", "On %(count)s lists", 3),
            "many": ungettext("On %(count)s list", "On %(count)s lists", 11),
            "other": ungettext("On %(count)s list", "On %(count)s lists", 100),
        },
        "recentLists": _("Recently used"),
        "pinnedLists": _("On this book and recently used"),
        "otherLists": _("Other lists"),
        "addedToList": _("Added to %(name)s"),
        "removedFromList": _("Removed from %(name)s"),
        "manageLists": _("Manage lists"),
        "errorGeneric": _("Something went wrong. Please try again."),
        "addDate": _("Add date"),
        "whenFinished": _("When did you finish this book?"),
        "skipDate": _("Skip"),
        "today": _("Today"),
        "inYear": _("In %(year)s"),
        "otherDate": _("Other date"),
        "year": _("Year"),
        "month": _("Month"),
        "day": _("Day"),
        "saveDate": _("Save"),
        "removeDate": _("Remove date"),
        # book-state.js
        "movedTo": _("Moved to %(shelf)s"),
        "undo": _("Undo"),
    }
