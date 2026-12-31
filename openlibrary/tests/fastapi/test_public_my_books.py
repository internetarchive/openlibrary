"""Tests for reading log endpoints — regression checks for #12770.

Uses the fastapi_client fixture which imports ALL routers in production order,
so route conflicts like the one in #12770 are caught.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import web

if TYPE_CHECKING:
    import pytest
    from fastapi.testclient import TestClient


class TestReadingLogRoute:
    """Reading log should not be shadowed by the lists catch-all route."""

    def test_want_to_read_route_returns_200(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        mock_user = MagicMock()
        mock_user.preferences.return_value.get.return_value = "yes"
        monkeypatch.setattr(
            "openlibrary.fastapi.public_my_books.site",
            _mock_site_context_returning(mock_user),
        )
        mock_reading_log = MagicMock()
        mock_reading_log_instance = mock_reading_log.return_value
        mock_reading_log_instance.get_works_async = AsyncMock(return_value=MagicMock(docs=[], total_results=0))
        monkeypatch.setattr("openlibrary.fastapi.public_my_books.ReadingLog", mock_reading_log)

        resp = fastapi_client.get("/people/testuser/books/want-to-read.json")
        # If it reaches the reading-log handler with a public user, it returns 200
        assert resp.status_code == 200

    def test_later_page_reports_the_shelf_total(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        reading_log = _mock_reading_log(monkeypatch, docs=[_work_doc()], total_results=250, shelf_count=7)

        response = fastapi_client.get("/people/testuser/books/want-to-read.json?page=2&limit=1")

        assert response.status_code == 200
        assert response.json()["numFound"] == 250
        assert reading_log.get_works_async.await_args.args[1] == 2

    def test_search_reports_the_number_of_matches(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """A full page of search results must report the matches, not the whole shelf (as the HTML page does)."""
        reading_log = _mock_reading_log(monkeypatch, docs=[_work_doc()], total_results=5, shelf_count=250)

        response = fastapi_client.get("/people/testuser/books/want-to-read.json?q=harry&limit=1")

        assert response.status_code == 200
        assert reading_log.get_works_async.await_args.kwargs["q"] == "harry"
        assert response.json()["numFound"] == 5

    def test_ebooks_mode_reports_the_number_of_matches(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        reading_log = _mock_reading_log(monkeypatch, docs=[_work_doc()], total_results=5, shelf_count=250)
        monkeypatch.setattr("openlibrary.fastapi.public_my_books.get_fulltext_min", lambda: "printdisabled")

        response = fastapi_client.get("/people/testuser/books/want-to-read.json?mode=ebooks&limit=1")

        assert response.status_code == 200
        assert reading_log.get_works_async.await_args.kwargs["fq"] == ["ebook_access:[printdisabled TO *]"]
        assert response.json()["numFound"] == 5

    def test_a_failed_shelf_search_still_answers(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """`total_results` is None when Solr fails; the endpoint must answer, not raise."""
        _mock_reading_log(monkeypatch, docs=[], total_results=None)

        response = fastapi_client.get("/people/testuser/books/want-to-read.json?q=harry")

        assert response.status_code == 200
        assert response.json() == {"page": 1, "numFound": 0, "reading_log_entries": []}

    def test_offset_does_not_discard_page(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """`offset` is not a parameter of this endpoint, so it must not send the reader back to page 1."""
        reading_log = _mock_reading_log(monkeypatch, docs=[_work_doc()], total_results=250)

        response = fastapi_client.get("/people/testuser/books/want-to-read.json?page=3&offset=0&limit=1")

        assert response.status_code == 200
        assert response.json()["page"] == 3
        assert reading_log.get_works_async.await_args.args[1] == 3

    def test_private_reading_log_returns_403(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        mock_user = MagicMock()
        mock_user.preferences.return_value.get.return_value = "no"
        monkeypatch.setattr(
            "openlibrary.fastapi.public_my_books.site",
            _mock_site_context_returning(mock_user),
        )

        resp = fastapi_client.get("/people/testuser/books/want-to-read.json")
        assert resp.status_code == 403

    def test_nonexistent_user_returns_404(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            "openlibrary.fastapi.public_my_books.site",
            _mock_site_context_returning(None),
        )

        resp = fastapi_client.get("/people/nobody/books/want-to-read.json")
        assert resp.status_code == 404


def _mock_site_context_returning(user):
    """Build a mock 'site' ContextVar whose .get() returns a site-like object.

    The returned mock-site's .get(key) returns *user* so that the reading-log
    handler can look up "/people/{username}".
    """
    mock_site = MagicMock()
    mock_site.get.return_value = user
    mock_context = MagicMock()
    mock_context.get.return_value = mock_site
    return mock_context


def _work_doc(key: str = "/works/OL42W") -> web.storage:
    return web.storage(
        key=key,
        title="Test work",
        author_key=[],
        author_name=[],
        first_publish_year=None,
        lending_edition_s=None,
        edition_key=[],
        cover_i=None,
        cover_edition_key=None,
    )


def _mock_reading_log(monkeypatch: pytest.MonkeyPatch, docs: list, total_results: int | None, shelf_count: int = 250):
    """Patch the handler's site and ReadingLog, and return the mocked ReadingLog instance.

    `shelf_count` differs from `total_results` on purpose, so a test fails if the count
    comes from the whole shelf instead of from the query's own results.
    """
    mock_user = MagicMock()
    mock_user.preferences.return_value.get.return_value = "yes"
    monkeypatch.setattr(
        "openlibrary.fastapi.public_my_books.site",
        _mock_site_context_returning(mock_user),
    )
    mock_reading_log = MagicMock()
    instance = mock_reading_log.return_value
    instance.get_works_async = AsyncMock(return_value=MagicMock(docs=docs, total_results=total_results))
    instance.count_shelf = AsyncMock(return_value=shelf_count)
    monkeypatch.setattr("openlibrary.fastapi.public_my_books.ReadingLog", mock_reading_log)
    return instance
