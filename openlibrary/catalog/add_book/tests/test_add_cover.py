from unittest.mock import MagicMock

import httpx2
import pytest
import web

from infogami import config
from openlibrary.catalog import add_book

UPLOAD_URL = "https://covers.openlibrary.org/b/upload2"


def make_response(status_code=200, **kwargs):
    return httpx2.Response(status_code, request=httpx2.Request("POST", UPLOAD_URL), **kwargs)


@pytest.fixture
def cover_post(monkeypatch):
    monkeypatch.setattr(config, "coverstore_url", "https://covers.openlibrary.org", raising=False)
    monkeypatch.setattr(web.ctx, "ip", "127.0.0.1", raising=False)
    sleeps = []
    post = MagicMock()
    monkeypatch.setattr(add_book, "sleep", sleeps.append)
    monkeypatch.setattr(add_book.httpx2, "post", post)
    return post, sleeps


def test_add_cover_success(cover_post):
    post, sleeps = cover_post
    post.return_value = make_response(json={"id": 1234})

    assert add_book.add_cover("http://example.com/cover.jpg", "/books/OL1M", account_key="/people/ol") == 1234
    assert post.call_count == 1
    assert sleeps == []
    assert post.call_args.args == (UPLOAD_URL,)
    assert post.call_args.kwargs == {
        "data": {
            "author": "/people/ol",
            "source_url": "http://example.com/cover.jpg",
            "olid": "OL1M",
            "ip": "127.0.0.1",
        },
        "timeout": None,
        "follow_redirects": True,
    }


def test_add_cover_retries_then_succeeds(cover_post):
    post, sleeps = cover_post
    post.side_effect = [
        make_response(content=b""),
        make_response(text="None"),
        make_response(json={"id": 42}),
    ]

    assert add_book.add_cover("http://example.com/cover.jpg", "/books/OL1M", account_key="/people/ol") == 42
    assert post.call_count == 3
    assert sleeps == [2, 2]


def test_add_cover_500_raises_cover_not_saved(cover_post):
    post, sleeps = cover_post
    post.return_value = make_response(500, text="boom")

    with pytest.raises(add_book.CoverNotSaved, match="boom"):
        add_book.add_cover("http://example.com/cover.jpg", "/books/OL1M", account_key="/people/ol")
    assert post.call_count == 1
    assert sleeps == []


@pytest.mark.parametrize("response_kwargs", [{"content": b""}, {"json": {"message": "Invalid URL"}}])
def test_add_cover_exhausts_attempts(response_kwargs, cover_post):
    post, sleeps = cover_post
    post.return_value = make_response(**response_kwargs)

    assert add_book.add_cover("http://example.com/cover.jpg", "/books/OL1M", account_key="/people/ol") is None
    assert post.call_count == 10
    assert sleeps == [2] * 10


def test_add_cover_json_decode_error_propagates(cover_post):
    post, sleeps = cover_post
    post.return_value = make_response(content=b"not json")

    with pytest.raises(ValueError, match="Expecting value"):
        add_book.add_cover("http://example.com/cover.jpg", "/books/OL1M", account_key="/people/ol")
    assert post.call_count == 1
    assert sleeps == []


def test_add_cover_transport_error_propagates(cover_post):
    post, sleeps = cover_post
    post.side_effect = httpx2.ConnectError("refused")

    with pytest.raises(httpx2.ConnectError):
        add_book.add_cover("http://example.com/cover.jpg", "/books/OL1M", account_key="/people/ol")
    assert post.call_count == 1
    assert sleeps == []
