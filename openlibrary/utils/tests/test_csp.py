from openlibrary.utils import csp


def test_policy_reports_inline_and_eval_without_collecting_anything():
    assert "script-src 'self' " in csp.POLICY
    assert "'unsafe-inline'" not in csp.POLICY
    assert "'unsafe-eval'" not in csp.POLICY
    assert "report-uri" not in csp.POLICY
    assert "report-to" not in csp.POLICY
