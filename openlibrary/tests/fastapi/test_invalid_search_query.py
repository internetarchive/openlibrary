"""A query with an invalid LCC range bound answers 400 on every route, instead of crashing."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi.work_search import pages

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI

MESSAGE = "Invalid Library of Congress Classification: 5"


@pytest.mark.usefixtures("request_context_fixture")
@pytest.mark.parametrize(
    "url",
    [
        "/search.json?q=lcc:[NC1 TO 5]",
        "/partials/LazyCarousel.json?query=lcc:[NC1 TO 5]",
        "/partials/CarouselLoadMore.json?queryType=SEARCH&q=lcc:[NC1 TO 5]",
    ],
    ids=["search.json", "LazyCarousel", "CarouselLoadMore"],
)
def test_json_routes_answer_400(fastapi_client: TestClient, url: str):
    response = fastapi_client.get(url)

    assert response.status_code == 400
    assert response.json() == {"detail": MESSAGE}


def test_search_page_shows_the_error_and_keeps_the_query(site_page_app: Callable[..., FastAPI]):
    response = TestClient(site_page_app(pages)).get("/search?q=lcc:[NC1 TO 5]")

    assert response.status_code == 400
    assert MESSAGE in response.text
    assert 'value="lcc:[NC1 TO 5]"' in response.text
    assert "No matching books or authors" not in response.text
