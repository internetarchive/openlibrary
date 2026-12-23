import threading
import time
from unittest.mock import Mock

import pytest
import requests
from prometheus_client import REGISTRY

from openlibrary.plugins.openlibrary import pd
from openlibrary.utils import server_timing

DOCS = [{"identifier": "b_org", "title": "beta School"}, {"identifier": "a_org", "title": "Alpha Library"}]
ORGS = [DOCS[1], DOCS[0]]

LOGGED = "Could not fetch the print disability organizations"


def calls_counted_as_ok() -> float:
    labels = {"server": server_timing._server, "call": "ia-pd-orgs", "outcome": "ok"}
    return REGISTRY.get_sample_value("ol_backend_call_seconds_count", labels) or 0


def answer(status=200, docs=DOCS):
    response = Mock(status_code=status)
    response.json.return_value = {"response": {"docs": docs}}
    if status >= 400:
        response.raise_for_status.side_effect = requests.HTTPError
    return Mock(return_value=response)


FAILURES = [
    Mock(side_effect=requests.Timeout),
    Mock(side_effect=requests.ConnectionError),
    answer(503),
    answer(docs=[]),
    answer(docs=[{"identifier": "c_org", "title": None}]),
]


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failure_with_nothing_cached_is_not_cached(monkeypatch, caplog, failure):
    monkeypatch.setattr(pd.requests, "get", failure)
    ok_before = calls_counted_as_ok()
    assert pd.cached_pd_org_query() == []
    assert LOGGED in caplog.text
    assert calls_counted_as_ok() == ok_before

    monkeypatch.setattr(pd.requests, "get", answer())
    assert pd.cached_pd_org_query() == ORGS
    assert calls_counted_as_ok() == ok_before + 1


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_refresh_keeps_the_cached_list(monkeypatch, caplog, failure):
    monkeypatch.setattr(pd.requests, "get", answer())
    assert pd.cached_pd_org_query() == ORGS

    two_days_later = time.time() + 2 * pd.DAY_SECS
    monkeypatch.setattr(time, "time", lambda: two_days_later)
    failure.reset_mock()
    monkeypatch.setattr(pd.requests, "get", failure)
    # The first read starts a refresh, and the second shows what it left in the cache.
    for _ in range(2):
        before = set(threading.enumerate())
        assert pd.cached_pd_org_query() == ORGS
        for thread in set(threading.enumerate()) - before:
            thread.join()
    assert LOGGED in caplog.text
    assert failure.call_args.kwargs["timeout"] == 5
