"""`/feed`: the RSS feed of recent changes."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from openlibrary.core.jinja import render_jinja_template
from openlibrary.utils.request_context import site

router = APIRouter()

LIMIT = 50
NON_DATA_FIELDS = {"id", "revision", "latest_revision", "last_modified", "created"}


def _format_date(dt: datetime) -> str:
    """Convert a GMT datetime into an RFC 822 date, as PyRSS2Gen does."""
    weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{weekdays[dt.weekday()]}, {dt.day:02d} {months[dt.month - 1]} {dt.year:04d} {dt.hour:02d}:{dt.minute:02d}:{dt.second:02d} GMT"


def _page_fields(page: Any) -> dict[str, Any]:
    if page is None:
        return {}
    data = page.dict() if hasattr(page, "dict") else page
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if key not in NON_DATA_FIELDS}


def _display(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _diff_rows(a: Any, b: Any) -> list[dict[str, str]]:
    a_fields = _page_fields(a)
    b_fields = _page_fields(b)
    rows = []
    for field in sorted(a_fields.keys() | b_fields.keys()):
        in_a = field in a_fields
        in_b = field in b_fields
        left = a_fields.get(field)
        right = b_fields.get(field)
        if in_a and in_b and left == right:
            continue
        kind = "add" if not in_a else "rem" if not in_b else "mod"
        rows.append({"field": field, "kind": kind, "left": _display(left), "right": _display(right)})
    return rows


def _diff_table(current_site: Any, key: str, revision: int) -> str:
    b = current_site.get(key, revision)
    rev_a = revision - 1
    if rev_a == 0:
        a = current_site.new(key, {})
    else:
        a = current_site.get(key, rev_a)
    rows = _diff_rows(a, b)
    return render_jinja_template("feed_diff.html.jinja", rows=rows, a_revision=rev_a, b_revision=revision)


def _recent_changes(current_site: Any, key: str | None) -> list[Any]:
    query: dict[str, Any] = {"sort": "-created"}
    if key is not None:
        query["key"] = key
    query["limit"] = LIMIT
    query["offset"] = 0
    return current_site.versions(query)


@router.api_route("/feed", methods=["GET", "HEAD"], response_class=Response, include_in_schema=False)
def recent_changes_feed(request: Request, key: str | None = None) -> Response:
    current_site = site.get()
    changes = []
    for change in _recent_changes(current_site, key):
        changes.append(
            {
                "key": change.key,
                "revision": change.revision,
                "comment": change.comment or "",
                "author": change.author,
                "ip": change.ip,
                "created": _format_date(change.created),
                "diff": _diff_table(current_site, change.key, change.revision),
            }
        )
    home = f"{request.url.scheme}://{request.url.netloc}"
    body = render_jinja_template("feed.xml.jinja", site=home, changes=changes)
    return Response(body, media_type="application/rss+xml")
