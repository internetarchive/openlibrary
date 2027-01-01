"""Rendering of the search page's sidebar facets and selected-facet chips."""

from typing import NamedTuple

from infogami.utils.view import public
from openlibrary.core.helpers import commify
from openlibrary.core.jinja import get_jinja_env
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.code import changequery
from openlibrary.plugins.upstream.utils import get_language_name
from openlibrary.plugins.worksearch.code import (
    SearchResponse,
    get_active_availability,
    get_availability_label,
    get_facet_map,
    search_q_list,
)
from openlibrary.utils.request_context import get_request_lang

# Search sidebar facets: how many entries each facet shows before "More", and
# how many more each click reveals. Read by hydrateFacet() in search.js from
# the sidebar's data-config attribute.
SEARCH_FACETS_CONFIG = {"start_facet_count": 5, "facet_inc": 10}

# data-ol-link-track labels of the sidebar facet chips, by facet header. Its keys
# are the facets the sidebar shows.
SEARCH_FACET_TRACK_NAMES = {
    "author_key": "Author",
    "subject_facet": "Subjects",
    "person_facet": "People",
    "place_facet": "Places",
    "time_facet": "Times",
    "first_publish_year": "FirstPublished",
    "publisher_facet": "Publisher",
    "language": "Language",
}


class SelectedFacetChip(NamedTuple):
    """One removable facet chip on the search results page."""

    label: str
    # Full accessible label including the tooltip prefix (e.g. "Author: Mark
    # Twain"), or None when the facet has no tooltip configured.
    accessible_label: str | None
    del_url: str


class FacetEntry(NamedTuple):
    """One clickable facet value in the search sidebar."""

    label: str
    # Pre-formatted (commified) count rendered into the chip's count attribute.
    # Named count_html to avoid shadowing tuple.count().
    count_html: str
    url: str
    title: str
    track: str
    hidden: bool


class FacetGroup(NamedTuple):
    """One facet section (header + entries) in the search sidebar."""

    header: str
    label: str
    merge_url: str | None
    entries: list[FacetEntry]
    more_less: bool


def render_search_facet(
    header: str,
    param: dict,
    facet_counts: list[tuple[str, str, int]],
    path: str,
    query: dict,
    show_merge_authors: bool = False,
) -> str:
    """Render one facet of the search sidebar (search/work_search_facet.html.jinja).

    Returns an empty string when there are too few values to choose between.
    `query` is the current query string as a dict (list values for repeated params).
    """
    counts = [i for i in facet_counts if i[0] not in param.get(header, [])]
    if len(counts) <= 1:
        return ""

    start_facet_count = SEARCH_FACETS_CONFIG["start_facet_count"]

    def add_facet_url(v: str) -> str:
        return changequery(query=dict(query), page=None, _path=path, **{header: param.get(header, []) + [v]})

    merge_url = None
    if header == "author_key" and show_merge_authors:
        merge_url = "/authors/merge?records=" + ",".join(k for k, _display, _count in counts)
    entries = [
        FacetEntry(
            label=display,
            count_html=commify(count),
            url=add_facet_url(k),
            title=_("Filter results for %(facet)s", facet=display),
            track="SearchFacet|" + SEARCH_FACET_TRACK_NAMES[header],
            hidden=num > start_facet_count,
        )
        for num, (k, display, count) in enumerate(counts, start=1)
    ]
    facet = FacetGroup(
        header=header,
        label=dict(get_facet_map())[header],
        merge_url=merge_url,
        entries=entries,
        more_less=len(entries) > start_facet_count,
    )
    return get_jinja_env().get_template("search/work_search_facet.html.jinja").render(f=facet).strip()


# Facets surfaced by the filter row rather than as chips, mirroring the
# header search modal: `has_fulltext` / `public_scan` / `print_disabled` by
# the availability toggle, and `language` by the language popover.
FILTER_ROW_FACETS = {"has_fulltext", "public_scan_b", "language"}


def get_selected_facet_labels(param: dict, facet_counts: dict | None) -> list[tuple[str, str, str]]:
    """The (facet, value, display name) of each selected facet the filter row doesn't cover.

    A selected author is left out until `facet_counts` has its name, as its value is a bare
    OL ID. Any other value is already a usable display name.
    """
    selected = []
    for header, _label in get_facet_map():
        if header in FILTER_ROW_FACETS or not param.get(header):
            continue
        display_by_key = {k: display for k, display, _count in (facet_counts or {}).get(header, [])}
        for v in param[header]:
            if header == "author_key" and v not in display_by_key:
                continue
            selected.append((header, v, display_by_key.get(v, v)))
    return selected


def work_search_title(param: dict, facet_counts: dict | None = None) -> str:
    """Page title for /search: led by the query and filters, so tabs and history tell searches apart."""
    parts = [query] if (query := " ".join(search_q_list(param))) else []
    if (availability := get_active_availability(param)) != "all":
        parts.append(get_availability_label(availability))
    # get_lang() reads web.ctx.lang, which FastAPI doesn't populate.
    user_lang = get_request_lang()
    parts.extend(get_language_name(f"/languages/{code}", user_lang) for code in param.get("language", []))
    parts.extend(label for _header, _value, label in get_selected_facet_labels(param, facet_counts))
    return _("%(query)s - Book search", query=", ".join(parts)) if parts else _("Book search")


@public
def render_selected_search_facets(
    param: dict,
    search_response: SearchResponse,
    path: str | None = None,
    query: dict | None = None,
) -> str:
    """Render the "selected facets" chips (search/work_search_selected_facets.html.jinja)."""
    query = query or {}
    # Built per call (not at module level) so gettext resolves the current
    # request's language rather than whatever was active at startup.
    fulltext_names = {"true": "Ebooks", "false": "Exclude ebooks"}
    facet_tooltips = {
        "first_publish_year": _("First published in"),
        "publisher_facet": _("Published by"),
        "author_key": _("Author"),
    }

    def del_facet_url(k: str, v: str) -> str:
        if k != "has_fulltext":
            return changequery(page=None, _path=path, query=dict(query), **{k: [i for i in param.get(k, []) if i != v]})
        else:
            return changequery(page=None, _path=path, query=dict(query), **{k: None})

    active_availability = get_active_availability(param) if param else "all"

    def make_chip(header: str, v: str, label: str) -> SelectedFacetChip:
        prefix = facet_tooltips.get(header)
        return SelectedFacetChip(
            label=label,
            accessible_label=f"{prefix}: {label}" if prefix else None,
            del_url=del_facet_url(header, v),
        )

    def build_other_chips() -> list[SelectedFacetChip]:
        return [make_chip(header, v, label) for header, v, label in get_selected_facet_labels(param, search_response.facet_counts)]

    # Legacy non-UI facets: has_fulltext / public_scan_b aren't sticky filters
    # owned by the filter row, so they still get removable chips here. Skip
    # has_fulltext when an availability value is active, since the toggle in the
    # filter row already represents it (avoids a redundant "Ebooks" chip for the
    # same param).
    # Legacy chips are only shown alongside non-special ones — a URL with only
    # legacy params (e.g. ?has_fulltext=true) gets no chip bar at all.
    def build_legacy_chips() -> list[SelectedFacetChip]:
        if not other_chips:
            return []
        chips = []
        if active_availability == "all":
            for k, label in fulltext_names.items():
                if k in param.get("has_fulltext", []):
                    chips.append(make_chip("has_fulltext", k, label))
        # TODO: Consider removing public_scan_b handling. No UI exposes
        # this facet (the sidebar skips it), so it only triggers via
        # manually crafted URLs like /search?public_scan_b=true.
        for k, label in (("true", _("Only Classic eBooks")), ("false", _("Classic eBooks hidden"))):
            if k in param.get("public_scan_b", []):
                chips.append(make_chip("public_scan_b", k, label))
        return chips

    other_chips = build_other_chips()
    chips = other_chips + build_legacy_chips() if param and not search_response.error else []

    template = get_jinja_env().get_template("search/work_search_selected_facets.html.jinja")
    return template.render(chips=chips)
