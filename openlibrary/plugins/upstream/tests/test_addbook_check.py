"""books/check.html.jinja: the possible-matches page re-posts the add form."""

import pytest
import web
from bs4 import BeautifulSoup

from openlibrary.core.jinja import render_jinja_template
from openlibrary.utils.request_context import rendered_keys


class TestCheckTemplate:
    @pytest.fixture(autouse=True)
    def lang(self, request_context_fixture):
        request_context_fixture(lang="en")
        token = rendered_keys.set(set())
        yield
        rendered_keys.reset(token)

    def render(self, recaptcha=None, title="Moby Dick", author="Herman Melville"):
        d = web.storage(
            title=title,
            publisher="Harper",
            publish_date="1851",
            id_name="isbn_13",
            id_value="9780000000000",
            web_book_url="https://example.com/moby",
            authors=[],
            author_names=[] if author is None else [author],
        )
        matches = [web.storage(key="/works/OL1W", title="Moby Dick", cover_url="", authors=[], edition_count=2, first_publish_year=1851)]
        return BeautifulSoup(
            render_jinja_template("books/check.html.jinja", d=d, matches=matches, recaptcha=recaptcha),
            "lxml",
        )

    def test_reposts_every_add_field(self):
        form = self.render().find("form", id="addbook")
        fields = {el["name"]: el["value"] for el in form.find_all("input")}
        assert fields["book_title"] == "Moby Dick"
        assert fields["web_book_url"] == "https://example.com/moby"
        assert "title" not in fields

    def test_without_captcha_the_form_stays_hidden(self):
        form = self.render().find("form", id="addbook")
        assert "hidden" in form["class"]
        assert form.find(class_="g-recaptcha") is None

    def test_captcha_renders_inside_the_form_above_the_matches(self):
        soup = self.render(recaptcha=web.storage(public_key="pk", script_url="https://captcha.example/api.js"))
        form = soup.find("form", id="addbook")
        assert "hidden" not in form["class"]
        assert form.find(class_="g-recaptcha")["data-sitekey"] == "pk"
        assert form.find(id="recaptcha-needed") is not None
        assert form.find_next(id="searchResults") is not None

    def test_title_and_author_are_text_not_markup(self):
        payload = '<img src=x onerror="alert(1)">'
        instruct = self.render(title=payload, author=payload).find("p", class_="instruct")
        assert instruct.find("img") is None
        assert [b.get_text() for b in instruct.find_all("b")] == [payload, payload]

    def test_renders_without_an_author(self):
        soup = self.render(author=None)
        assert [bold.get_text() for bold in soup.find("p", class_="instruct").find_all("b")] == ["Moby Dick", ""]
        form = soup.find("form", id="addbook")
        assert not [el for el in form.find_all("input") if el["name"].startswith(("authors--", "author_names--"))]
