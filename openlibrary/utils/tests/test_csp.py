import pytest

from openlibrary.utils import csp


def test_policy_does_not_allow_inline_or_eval():
    # Otherwise it stops reporting the inline JS it exists to show.
    assert "'unsafe-inline'" not in csp.POLICY
    assert "'unsafe-eval'" not in csp.POLICY
    assert "script-src 'self' " in csp.POLICY


def test_policy_has_no_report_destination():
    # Violations are only logged in the browser; nothing is collected.
    assert "report-uri" not in csp.POLICY
    assert "report-to" not in csp.POLICY


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        (None, True),
        ("text/html", True),
        ("text/html; charset=utf-8", True),
        ("TEXT/HTML", True),
        ("application/json", False),
        ("text/javascript; charset=utf-8", False),
        ("", False),
    ],
)
def test_applies_to(content_type, expected):
    assert csp.applies_to(content_type) is expected
