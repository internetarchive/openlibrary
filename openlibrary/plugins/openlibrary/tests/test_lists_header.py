"""lists/header.html: the "<name> / Lists" heading on a seed's lists page."""

import datetime as dt

import pytest
import web
from bs4 import BeautifulSoup

PAYLOAD = '<img src=x onerror="alert(1)">'


@pytest.fixture(autouse=True)
def lang(request_context_fixture):
    request_context_fixture(lang="en")


@pytest.mark.parametrize(
    "doc",
    [
        web.storage(key="/subjects/x", name=PAYLOAD),
        web.storage(key="/authors/OL1A", name=PAYLOAD, type=web.storage(key="/type/author")),
        web.storage(key="/books/OL1M", title=PAYLOAD, type=web.storage(key="/type/edition")),
        web.storage(key="/works/OL1W", title=PAYLOAD, type=web.storage(key="/type/work")),
        web.storage(key="/people/x", displayname=PAYLOAD, created=dt.datetime(2020, 1, 1), type=web.storage(key="/type/user")),
    ],
    ids=["subject", "author", "edition", "work", "user"],
)
def test_the_name_is_text_not_markup(render_template, doc):
    heading = BeautifulSoup(render_template("lists/header", doc, []), "lxml").find("h1")
    assert heading.find("img") is None
    assert heading.a.get_text() == PAYLOAD
    assert heading.a["href"] == doc.key
