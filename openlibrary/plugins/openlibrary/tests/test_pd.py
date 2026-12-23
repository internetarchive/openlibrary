import threading
import time
from unittest.mock import Mock

import pytest
import requests

from openlibrary.plugins.openlibrary import pd

DOCS = [{"identifier": "b_org", "title": "beta School"}, {"identifier": "a_org", "title": "Alpha Library"}]
ORGS = [DOCS[1], DOCS[0]]

LOGGED = "Could not fetch the print disability organizations"


def answer(status=200, docs=DOCS):
    response = Mock(status_code=status)
    response.json.return_value = {"response": {"docs": docs}}
    if status >= 400:
        response.raise_for_status.side_effect = requests.HTTPError
    return Mock(return_value=response)


FAILURES = [Mock(side_effect=requests.Timeout), Mock(side_effect=requests.ConnectionError), answer(503), answer(docs=[])]


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failure_with_nothing_cached_is_not_cached(monkeypatch, caplog, failure):
    monkeypatch.setattr(pd.requests, "get", failure)
    assert pd.cached_pd_org_query() == []
    assert LOGGED in caplog.text

    monkeypatch.setattr(pd.requests, "get", answer())
    assert pd.cached_pd_org_query() == ORGS


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_refresh_keeps_the_cached_list(monkeypatch, caplog, failure):
    monkeypatch.setattr(pd.requests, "get", answer())
    assert pd.cached_pd_org_query() == ORGS

    two_days_later = time.time() + 2 * pd.DAY_SECS
    monkeypatch.setattr(time, "time", lambda: two_days_later)
    failure.reset_mock()
    monkeypatch.setattr(pd.requests, "get", failure)
    before = set(threading.enumerate())
    assert pd.cached_pd_org_query() == ORGS
    for thread in set(threading.enumerate()) - before:
        thread.join()
    failure.assert_called_once()
    assert LOGGED in caplog.text
    assert failure.call_args.kwargs["timeout"] == 5
    assert pd.cached_pd_org_query() == ORGS
