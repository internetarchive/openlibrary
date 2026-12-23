"""Tests for GET /partials/NearbyBooks.json — the book page's "On the Same Shelf" row."""

import json
from unittest.mock import AsyncMock, patch

from openlibrary.plugins.openlibrary.partials import build_nearby_books_placeholder_config

URL = "/partials/NearbyBooks.json"


class TestNearbyBooksPartial:
    def test_takes_the_config_lazy_carousel_sends(self, fastapi_client):
        """lazy-carousel.js sends every config key but ``partial``, ``key`` included, as a query param."""
        config = json.loads(build_nearby_books_placeholder_config("/works/OL1W", "eng")["lazy_config_json"])
        del config["partial"]
        with patch("openlibrary.fastapi.partials.NearbyBooksPartial.generate_async", AsyncMock(return_value={"partials": "<div/>"})) as generate:
            response = fastapi_client.get(URL, params=config)

        assert response.status_code == 200
        assert response.json() == {"partials": "<div/>"}
        params = generate.await_args.kwargs["params"]
        assert (params.work_key, params.language) == ("/works/OL1W", "eng")
