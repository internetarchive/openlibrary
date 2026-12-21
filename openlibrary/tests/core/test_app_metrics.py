import re

import pytest
from prometheus_client import REGISTRY, Counter

from openlibrary.core import app_metrics
from openlibrary.utils import request_context
from openlibrary.utils.request_context import Visitor


def _value(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def _counters() -> list[Counter]:
    return [value for value in vars(app_metrics).values() if isinstance(value, Counter)]


def test_names_follow_the_conventions():
    counters = _counters()
    assert counters
    for counter in counters:
        for metric in counter.collect():
            assert re.fullmatch(r"ol_[a-z_]+", metric.name), metric.name
            assert metric.documentation
            for sample in metric.samples:
                # _created only where the app hasn't called disable_created_metrics()
                assert sample.name in (f"{metric.name}_total", f"{metric.name}_created")
                assert all(re.fullmatch(r"[a-z_]+", value) for value in sample.labels.values()), sample.labels


def test_every_labelled_combination_starts_at_zero():
    assert REGISTRY.get_sample_value("ol_loan_requests_total", {"loan_type": "browse", "outcome": "refused"}) is not None
    assert REGISTRY.get_sample_value("ol_loan_requests_total", {"loan_type": "none", "outcome": "unavailable"}) is not None
    assert REGISTRY.get_sample_value("ol_ia_account_link_changes_total", {"action": "unlink", "reason": "admin"}) is not None
    assert REGISTRY.get_sample_value("ol_bulk_tag_subject_changes_total", {"page": "book", "action": "remove"}) is not None


def test_loan_request_without_a_loan_type_is_none():
    before = _value("ol_loan_requests_total", loan_type="none", outcome="unavailable")
    app_metrics.loan_request(None, "unavailable")
    assert _value("ol_loan_requests_total", loan_type="none", outcome="unavailable") == before + 1


@pytest.mark.parametrize(
    ("action", "label"),
    [("join-waitinglist", "join_waitlist"), ("leave-waitinglist", "leave_waitlist"), ("borrow", "borrow"), ("something-else", "other")],
)
def test_lending_ia_error_labels(action, label):
    before = _value("ol_lending_ia_errors_total", action=label)
    app_metrics.lending_ia_error(action)
    assert _value("ol_lending_ia_errors_total", action=label) == before + 1


@pytest.mark.parametrize(
    ("current", "label"),
    [
        (None, "anonymous"),
        (Visitor(user_key=None, is_bot=True), "bot"),
        (Visitor(user_key="/people/x"), "logged_in"),
        (Visitor(user_key="/people/x", is_librarian=True), "logged_in"),
    ],
)
def test_reader_handoff_visitor(current, label):
    token = request_context.visitor.set(current)
    try:
        before = _value("ol_reader_handoffs_total", provider="ia", access="open_access", visitor=label)
        app_metrics.reader_handoff("ia", "open-access")
        assert _value("ol_reader_handoffs_total", provider="ia", access="open_access", visitor=label) == before + 1
    finally:
        request_context.visitor.reset(token)


def test_reader_handoff_ignores_unknown_values():
    app_metrics.reader_handoff("not-a-provider", "open_access")
    app_metrics.reader_handoff("ia", "buy")
    providers = {sample.labels["provider"] for metric in app_metrics.READER_HANDOFFS.collect() for sample in metric.samples}
    accesses = {sample.labels["access"] for metric in app_metrics.READER_HANDOFFS.collect() for sample in metric.samples}
    assert "not-a-provider" not in providers
    assert "buy" not in accesses


def test_reader_providers_match_the_registry():
    from openlibrary.book_providers import PROVIDER_ORDER  # noqa: PLC0415

    assert set(app_metrics.READER_PROVIDERS) == {provider.short_name for provider in PROVIDER_ORDER}


def test_invalid_session_cookies_are_labelled_session():
    before = _value("ol_human_check_invalid_cookies_total", cookie="session")
    app_metrics.human_check_invalid_cookie("session")
    assert _value("ol_human_check_invalid_cookies_total", cookie="session") == before + 1


def test_bulk_tag_request_counts_subjects():
    before_requests = _value("ol_bulk_tag_requests_total", page="search")
    before_added = _value("ol_bulk_tag_subject_changes_total", page="search", action="add")
    before_removed = _value("ol_bulk_tag_subject_changes_total", page="search", action="remove")

    app_metrics.bulk_tag_request("search", added=3, removed=1)

    assert _value("ol_bulk_tag_requests_total", page="search") == before_requests + 1
    assert _value("ol_bulk_tag_subject_changes_total", page="search", action="add") == before_added + 3
    assert _value("ol_bulk_tag_subject_changes_total", page="search", action="remove") == before_removed + 1
