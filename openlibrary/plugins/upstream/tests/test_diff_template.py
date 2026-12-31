"""Tests for the revision diff page (templates/diff.html)."""

import web

from openlibrary.mocks.mock_infobase import MockSite


def make_site() -> MockSite:
    site = MockSite()
    # find_diff() reads each property's expected type from the work's type.
    site.save({"key": "/type/link", "type": {"key": "/type/type"}})
    site.save(
        {
            "key": "/type/work",
            "type": {"key": "/type/type"},
            "properties": [
                {"name": "title", "expected_type": {"key": "/type/string"}},
                {"name": "links", "expected_type": {"key": "/type/link"}},
            ],
        }
    )
    return site


def make_work(
    site: MockSite,
    revision: int,
    links: list[tuple[str, str]],
    covers: list[int] | None = None,
):
    data = {
        "key": "/works/OL1W",
        "type": {"key": "/type/work"},
        "title": "A Work",
        "revision": revision,
        "links": [{"url": url, "title": title, "type": {"key": "/type/link"}} for url, title in links],
    }
    if covers is not None:
        data["covers"] = covers
    return site.new("/works/OL1W", data)


class TestDiffTemplate:
    def render(self, render_template, monkeypatch, a, b):
        monkeypatch.setitem(web.template.Template.globals, "get_version", lambda key, revision: None)
        return render_template("diff", a, b, show_header=False)

    def test_changed_link_is_shown(self, render_template, monkeypatch):
        """Changing a link's URL and title is a difference (#3414).

        Links are embedded objects without a key, and Thing equality compares keys,
        so two lists of links with the same length used to compare equal.
        """
        site = make_site()
        a = make_work(site, 1, [("https://example.com/old", "Old link")])
        b = make_work(site, 2, [("https://example.com/new", "New link")])

        html = self.render(render_template, monkeypatch, a, b)

        assert "Both the revisions are identical." not in html
        assert "https://example.com/old" in html
        assert "https://example.com/new" in html

    def test_changed_link_with_unchanged_cover_is_shown(self, render_template, monkeypatch):
        """A changed link is shown even when the work also has a cover (#3414).

        This is the "empty diff" symptom in #3414: the page rendered nothing at
        all, not even the "identical" message. The link change was hidden by the
        same key-equality bug, while the work's unchanged ``covers`` list emitted
        a blank diff row that suppressed the "identical" fallback. Only works that
        carry a cover hit this variant.
        """
        site = make_site()
        a = make_work(site, 1, [("https://example.com/old", "Old link")], covers=[123])
        b = make_work(site, 2, [("https://example.com/new", "New link")], covers=[123])

        html = self.render(render_template, monkeypatch, a, b)

        assert "https://example.com/old" in html
        assert "https://example.com/new" in html

    def test_identical_revisions(self, render_template, monkeypatch):
        site = make_site()
        a = make_work(site, 1, [("https://example.com/same", "Same link")])
        b = make_work(site, 2, [("https://example.com/same", "Same link")])

        html = self.render(render_template, monkeypatch, a, b)

        assert "Both the revisions are identical." in html
