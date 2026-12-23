"""The Matomo client against a real HTTP server.

The bugs in this area live in the seam between Matomo's wire format and our parsing of
it -- for instance ``dimension1``, which this endpoint returns flat and which an earlier
prototype read from a nested structure the API never sends, silently mislabelling every
visit. Unit tests with a stubbed client cannot see that. This can.

It lives here rather than under ``openlibrary/tests/`` because
``openlibrary/conftest.py`` has an autouse ``no_requests`` fixture that blocks
``requests`` outright, and overriding a repo-wide safety net to let one test
through is the wrong trade.
"""

import datetime as dt

import pytest
import requests

from openlibrary.core.matomo import MatomoClient

EXPECTED_COHORTS = {"visitor", "d0", "d1+", "d7+", "d14+", "d30+", "d90+"}
# matomoVisits in matomo.go
EXPECTED_VISITS = 12


@pytest.fixture(scope="module")
def matomo_url(mock_url):
    return f"{mock_url}/matomo"


@pytest.fixture
def client(matomo_url):
    return MatomoClient("mock-token", url=matomo_url)


def _recent() -> dt.datetime:
    """A `since` early enough to include the mock's whole fixed-epoch feed."""
    return dt.datetime.now(dt.UTC) - dt.timedelta(days=6)


class TestWireFormat:
    def test_dimension1_arrives_flat_on_the_visit(self, client):
        """This endpoint never returns the nested `customDimensions` it looks like it should."""
        fetch = client.get_visits_since(_recent())
        assert fetch.visits
        assert all(visit["dimension1"] in EXPECTED_COHORTS for visit in fetch.visits)
        assert all("customDimensions" not in visit for visit in fetch.visits)

    def test_every_cohort_label_survives_the_round_trip(self, client):
        """The cohort labels are the contract between Matomo and any consumer."""
        fetch = client.get_visits_since(_recent())
        assert {visit["dimension1"] for visit in fetch.visits} == EXPECTED_COHORTS

    def test_action_details_carry_events_and_page_views(self, client):
        fetch = client.get_visits_since(_recent())
        types = {action["type"] for visit in fetch.visits for action in visit["actionDetails"]}
        assert types == {"event", "action"}

    def test_a_caller_cannot_strip_the_token(self, client):
        """Fixed keys are applied after caller params, so the real token always wins."""
        rows = client._post("Live.getLastVisitsDetails", token_auth="", minTimestamp=0)
        assert len(rows) == EXPECTED_VISITS

    def test_the_mock_rejects_an_unauthenticated_request(self, matomo_url):
        """Matomo answers 200 with an error body rather than an HTTP status code."""
        body = requests.post(f"{matomo_url}/index.php", data={"method": "Live.getLastVisitsDetails"}, timeout=10).json()
        assert body["result"] == "error"


class TestPaginationOverHttp:
    def test_a_short_page_size_still_returns_the_whole_feed(self, client):
        fetch = client.get_visits_since(_recent(), page_size=5)
        assert len(fetch.visits) == EXPECTED_VISITS
        # Newest first, which is the order the real endpoint uses.
        ids = [int(visit["idVisit"]) for visit in fetch.visits]
        assert ids == sorted(ids, reverse=True)

    def test_no_visit_is_returned_twice_across_pages(self, client):
        fetch = client.get_visits_since(_recent(), page_size=5)
        ids = [visit["idVisit"] for visit in fetch.visits]
        assert len(ids) == len(set(ids)) == EXPECTED_VISITS

    def test_a_page_size_over_the_feed_size_returns_everything(self, client):
        fetch = client.get_visits_since(_recent(), page_size=500)
        assert len(fetch.visits) == EXPECTED_VISITS

    def test_a_clean_fetch_is_not_flagged_truncated(self, client):
        fetch = client.get_visits_since(_recent())
        assert fetch.truncated is False
        assert fetch.truncated_reason is None


class TestWindowFiltering:
    """`minTimestamp` is honoured by the mock, so window behaviour is testable.

    The fake feed is stamped from a fixed epoch rather than from the caller's
    filter; deriving it from the filter would make every visit pass by
    construction and this whole class vacuous.
    """

    def test_a_window_after_the_whole_feed_returns_nothing(self, client):
        fetch = client.get_visits_since(dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1))
        assert fetch.visits == []
        assert fetch.truncated is False

    def test_a_narrower_window_returns_fewer_visits(self, client):
        visits = client.get_visits_since(_recent()).visits
        midpoint = dt.datetime.fromtimestamp(visits[len(visits) // 2]["firstActionTimestamp"], dt.UTC)
        assert 0 < len(client.get_visits_since(midpoint).visits) < EXPECTED_VISITS
