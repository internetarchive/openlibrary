from unittest.mock import Mock

import pytest
import web

from openlibrary.plugins.upstream import edits


@pytest.mark.parametrize(
    ("query", "expected_mode", "expected_limit", "expected_status", "expected_count"),
    [
        ("mode=all&limit=20", "all", 20, None, 30),
        ("mode=all&limit=20&status=2&submitter=alice&reviewer=bob", "all", 20, "2", 7),
        ("mode=Closed&limit=50&status=0", "closed", 50, "0", 10),
    ],
)
def test_merge_queue_uses_validated_mode_and_filtered_pagination(monkeypatch, query, expected_mode, expected_limit, expected_status, expected_count):
    web.ctx.site = Mock()
    web.ctx.site.get_user.return_value = object()
    web.ctx.env = web.ctx.environ = web.storage(REQUEST_METHOD="GET", QUERY_STRING=query)

    queue = edits.CommunityEditsQueue
    get_requests = Mock(return_value=Mock(list=Mock(return_value=[])))
    count_calls = []

    def get_count(mode, **kwargs):
        count_calls.append((mode, kwargs))
        if kwargs.get("status") == "2":
            return 7
        if kwargs.get("status") == "0":
            return 10
        return {"open": 20, "closed": 10, "all": 30}[mode]

    monkeypatch.setattr(queue, "get_requests", get_requests)
    monkeypatch.setattr(queue, "get_counts_by_mode", get_count)
    monkeypatch.setattr(queue, "get_submitters", list)
    monkeypatch.setattr(queue, "get_reviewers", list)

    rendered = {}

    def capture_render(*args, **kwargs):
        rendered["args"] = args
        rendered["kwargs"] = kwargs
        return ""

    monkeypatch.setattr(edits, "render_template", capture_render)

    edits.community_edits_queue().GET()

    assert get_requests.call_args.kwargs["mode"] == expected_mode
    assert get_requests.call_args.kwargs["limit"] == expected_limit
    assert get_requests.call_args.kwargs["status"] == expected_status
    assert count_calls[-1] == (
        expected_mode,
        {
            "submitter": "alice" if "submitter=alice" in query else None,
            "reviewer": "bob" if "reviewer=bob" in query else None,
            "status": expected_status,
        },
    )
    assert rendered["args"][1]["open"] == 20
    assert rendered["args"][1]["closed"] == 10
    assert rendered["args"][3:] == (expected_mode, expected_limit, expected_count)
