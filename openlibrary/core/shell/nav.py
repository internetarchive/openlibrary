"""Shared navigation destinations for the site header and footer.

Two tables, each rendered by several surfaces with their own markup:

- ``browse_links()``: the desktop Browse popover and the mobile Browse tray
  (both ``shell/nav_popover.html.jinja``), the hamburger drawer
  (``shell/header.html.jinja``) and the footer's Discover group
  (``shell/footer.html.jinja``).
- ``contribute_links()``: the Contribute popover and tray
  (``shell/nav_popover.html.jinja``) and the footer's Contribute group.

Only the destination *table* is shared — what exists, where it points, and its
analytics slug. How a surface presents a destination stays in that surface's
template: a popover promotes the first few to featured rows with an icon and
a blurb, the drawer and footer render one flat list. Sharing the markup instead
would push icons and layout into this file and buy nothing, since the surfaces
genuinely differ.

Adding a destination is one edit here — the surfaces pick it up on their own.
Give it an icon in ``shell/nav_popover.html.jinja`` too, or the popover falls
back to a generic one.

Labels are translated per call rather than at import, so each list must be built
inside its function: module-level ``_()`` would freeze one request's locale for
the life of the process.
"""

from dataclasses import dataclass

from openlibrary.i18n import gettext as _


@dataclass(frozen=True)
class NavLink:
    """One navigation destination.

    ``track`` is the analytics action slug. It pairs with a per-surface category
    prefix and a positional rank to form the ``data-ol-link-track`` value
    ("category|action|label") that ``ol.analytics.js`` reads on click.
    """

    href: str
    text: str
    track: str


def browse_links() -> list[NavLink]:
    """Browse destinations, in the order surfaces should present them.

    Order is meaningful: the popover features the first four and lists the rest,
    and both surfaces derive their 1-based analytics rank from this position.
    """
    return [
        NavLink("/subjects", _("Subjects"), "Subjects"),
        NavLink("/trending", _("Trending"), "Trending"),
        NavLink("/explore", _("Library Explorer"), "Explore"),
        NavLink("/lists", _("Lists"), "Lists"),
        NavLink("/collections", _("Collections"), "Collections"),
        NavLink("/k-12", _("K-12 Student Library"), "K12Library"),
        NavLink("/booktalks", _("Book Talks"), "BookTalks"),
        NavLink("/random", _("Random Book"), "RandomBook"),
        NavLink("/advancedsearch", _("Advanced Search"), "AdvancedSearch"),
    ]


#: How many leading ``browse_links()`` entries the Browse popover promotes to
#: featured rows. The popover supplies an icon and blurb for exactly these.
BROWSE_FEATURED_COUNT = 4


def contribute_links() -> list[NavLink]:
    """Contribute destinations, in the order surfaces should present them.

    Order is meaningful in the same way as ``browse_links()``.
    """
    return [
        NavLink("/tasks", _("Tasks"), "Tasks"),
        NavLink("/books/add", _("Add a Book"), "AddBook"),
        NavLink("/recentchanges", _("Recent Edits"), "RecentEdits"),
        NavLink("/librarians", _("Librarians Portal"), "LibrariansPortal"),
        NavLink("/volunteer", _("Volunteer"), "Volunteer"),
    ]


#: How many leading ``contribute_links()`` entries the Contribute popover
#: promotes to featured rows.
CONTRIBUTE_FEATURED_COUNT = 2
