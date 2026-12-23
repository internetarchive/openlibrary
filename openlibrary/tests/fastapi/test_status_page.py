"""`/status` HTML page."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infogami import config
from openlibrary.core import async_cache
from openlibrary.fastapi.status import pages
from openlibrary.plugins.openlibrary import status as status_module
from openlibrary.solr.utils import SOLR_UPDATER_STATUS_KEY
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    import httpx2

DEV_MERGED_OUTPUT = """\
Updating to master
---
origin pull/14668/head # <b>Bulk</b> search
Merge made by the 'ort' strategy.
---
origin pull/14701/head # Status page
Merge conflict for PR #14701 (pinned abc1234) — skipping
---
origin master
Already up to date.
---
Done"""


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A testing server, where only the user named `maintainer` is a maintainer."""
    monkeypatch.setattr(status_module, "status_info", {"Host": "ol-dev1"})
    monkeypatch.setattr(status_module, "get_dev_merged_status", lambda: status_module.DevMergedStatus.from_output(DEV_MERGED_OUTPUT))
    monkeypatch.setattr(status_module, "_load_testing_state", lambda: status_module.TestingState(last_deploy_at="", prs=[]))
    monkeypatch.setattr(async_cache.cache, "get", AsyncMock(return_value=None))

    def current_user():
        user = site.get().get_user()
        return user and SimpleNamespace(is_maintainer=lambda: user.key == "/people/maintainer")

    monkeypatch.setattr("openlibrary.fastapi.status.get_current_user", current_user)
    return TestClient(site_page_app(pages))


def test_maintainers_see_build_result_and_panel(client: TestClient):
    html = client.get("/status", headers={"x-user": "maintainer"}).text

    assert "<title>Open Library server status | Open Library</title>" in html
    assert '<a href="https://github.com/internetarchive/openlibrary/pull/14668">#14668: &lt;b&gt;Bulk&lt;/b&gt; search</a>' in html
    assert "<code>origin master</code>" in html
    assert html.count("Merge failed") == 1
    assert "<dt>Host</dt>" in html
    assert '<ol-testing-environment maintainer="true"' in html


@pytest.mark.parametrize("headers", [{}, {"x-user": "visitor"}])
def test_others_see_a_notice_instead_of_the_panel(client: TestClient, headers: dict[str, Any]):
    html = client.get("/status", headers=headers).text

    assert "only visible to maintainers" in html
    assert "<ol-testing-environment" not in html


def test_production_shows_only_system_info(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(status_module, "get_dev_merged_status", lambda: None)
    monkeypatch.setattr(status_module, "_load_testing_state", lambda: None)
    html = client.get("/status", headers={"x-user": "maintainer"}).text

    assert "Last Build Result" not in html
    assert "maintainers" not in html
    assert "<dt>Host</dt>" in html


def test_status_page_says_how_far_behind_search_is(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _saved_progress(monkeypatch, behind=timedelta(hours=3), last_seen=timedelta(seconds=30))

    html = client.get("/status").text

    assert '<ol-search-status variant="section"' in html
    assert 'state="behind"' in html
    assert 'transactions-left="250"' in html


@pytest.mark.parametrize("local_dev", [True, False])
def test_only_local_dev_shows_search_when_nothing_saved_progress(client: TestClient, monkeypatch: pytest.MonkeyPatch, local_dev: bool):
    monkeypatch.setattr("openlibrary.fastapi.status.get_ol_env", lambda: SimpleNamespace(LOCAL_DEV=local_dev))

    html = client.get("/status").text

    assert ('<ol-search-status variant="section" state="unknown"' in html) == local_dev


def test_status_page_does_not_read_webpy_ctx(
    client: TestClient, webpy_leftovers: str, fetch_concurrently: Callable[[FastAPI, list[tuple[str, dict[str, str]]]], list[httpx2.Response]]
):
    users = ["maintainer", "visitor"] * 4
    # TestClient.app is typed as a bare ASGI app.
    responses = fetch_concurrently(cast(FastAPI, client.app), [("/status", {"x-user": user}) for user in users])
    for user, response in zip(users, responses):
        assert webpy_leftovers not in response.text
        # The component's script is on every maintainer's page, not only the first one a thread renders.
        assert ("ol-TestingEnvironment.js" in response.text) == (user == "maintainer")


def test_status_json_matches_the_status_page_table(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    sha = "abc1234def5678abc1234def5678abc1234def56"
    started = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(status_module, "status_info", {"Software version": sha, "Python version": "3.14.0", "Host": "ol-web-7d9f", "Start time": started})

    resp = fastapi_client.get("/status.json")

    assert resp.status_code == 200
    assert resp.json() == {"software_version": sha, "python_version": "3.14.0", "host": "ol-web-7d9f", "start_time": "2026-11-30T12:00:00Z"}


def test_status_json_before_setup_has_null_fields(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(status_module, "status_info", {})

    assert fastapi_client.get("/status.json").json() == {"software_version": None, "python_version": None, "host": None, "start_time": None}


def _saved_progress(monkeypatch: pytest.MonkeyPatch, behind: timedelta, last_seen: timedelta, backlog_shrink_rate: float | None = None) -> None:
    now = datetime.now(UTC)
    progress = {
        "transaction": 1000,
        "force_update": 0,
        "indexed_through": (now - behind).isoformat(),
        "latest_transaction": 1250,
        "updated_at": (now - last_seen).isoformat(),
        "backlog_shrink_rate": backlog_shrink_rate,
    }
    monkeypatch.setattr(async_cache.cache, "get", AsyncMock(return_value=progress))


@pytest.mark.parametrize(
    ("behind", "last_seen", "state"),
    [
        (timedelta(minutes=5), timedelta(seconds=30), "ok"),
        (timedelta(hours=3), timedelta(seconds=30), "behind"),
        (timedelta(minutes=5), timedelta(minutes=30), "stalled"),
    ],
)
def test_search_status(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch, behind, last_seen, state: str):
    _saved_progress(monkeypatch, behind, last_seen)

    body = fastapi_client.get("/search/status.json").json()

    assert body["state"] == state
    assert body["transactions_left"] == 250
    assert abs(body["lag_seconds"] - behind.total_seconds()) < 5


@pytest.mark.parametrize(("backlog_shrink_rate", "catch_up_in"), [(0.5, timedelta(seconds=500)), (-0.5, None), (None, None)])
def test_search_status_estimates_when_search_catches_up(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch, backlog_shrink_rate, catch_up_in):
    _saved_progress(monkeypatch, timedelta(hours=3), timedelta(0), backlog_shrink_rate)

    catch_up_at = fastapi_client.get("/search/status.json").json()["catch_up_at"]

    if catch_up_in is None:
        assert catch_up_at is None
    else:
        assert abs(datetime.fromisoformat(catch_up_at) - datetime.now(UTC) - catch_up_in) < timedelta(seconds=5)


def test_search_status_before_the_updater_saves_anything(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(async_cache.cache, "get", AsyncMock(return_value=None))

    assert fastapi_client.get("/search/status.json").json() == {
        "state": "unknown",
        "up_to_date_through": None,
        "lag_seconds": None,
        "transactions_left": None,
        "updater_last_seen": None,
        "catch_up_at": None,
    }


def _progress_payload() -> dict:
    now = datetime.now(UTC)
    return {
        "transaction": 1000,
        "force_update": 0,
        "indexed_through": (now - timedelta(minutes=5)).isoformat(),
        "latest_transaction": 1250,
        "updated_at": now.isoformat(),
        "backlog_shrink_rate": None,
    }


def test_saving_search_status_writes_the_progress_to_the_cache(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "solr_updater_status_secret", "s3cret", raising=False)
    set_mock = AsyncMock()
    monkeypatch.setattr(async_cache.cache, "set", set_mock)

    response = fastapi_client.post("/search/status.json", headers={"Authorization": "Bearer s3cret"}, json=_progress_payload())

    assert response.status_code == 204
    await_args = set_mock.await_args
    assert await_args is not None
    key, saved = await_args.args
    assert key == SOLR_UPDATER_STATUS_KEY
    assert saved["transaction"] == 1000
    assert saved["latest_transaction"] == 1250


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", "s3cret"])
def test_saving_search_status_rejects_a_missing_or_wrong_key(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch, authorization: str | None):
    monkeypatch.setattr(config, "solr_updater_status_secret", "s3cret", raising=False)
    set_mock = AsyncMock()
    monkeypatch.setattr(async_cache.cache, "set", set_mock)

    headers = {"Authorization": authorization} if authorization else {}
    response = fastapi_client.post("/search/status.json", headers=headers, json=_progress_payload())

    assert response.status_code == 403
    set_mock.assert_not_awaited()


def test_saving_search_status_is_closed_without_a_configured_secret(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "solr_updater_status_secret", None, raising=False)
    set_mock = AsyncMock()
    monkeypatch.setattr(async_cache.cache, "set", set_mock)

    response = fastapi_client.post("/search/status.json", headers={"Authorization": "Bearer anything"}, json=_progress_payload())

    assert response.status_code == 404
    set_mock.assert_not_awaited()
