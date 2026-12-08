from datetime import date
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from openlibrary.core.jinja import get_jinja_env, render_jinja_template
from openlibrary.core.lists.model import count_seeds
from openlibrary.plugins.openlibrary import lists_landing
from openlibrary.plugins.openlibrary.lists_landing import is_showcase_candidate

BLURB = "One book for each month of the year."


@pytest.mark.parametrize(
    ("name", "blurb", "item_count", "expected"),
    [
        ("A year in the garden", BLURB, 12, True),
        ("A year in the garden", "", 12, False),
        ("A year in the garden", BLURB, 4, False),
        ("A year in the garden", BLURB, 644, False),
        ("A", BLURB, 12, False),
        ("VJ TBR", BLURB, 12, False),
        ("Holiday TO READ", BLURB, 12, False),
        ("Books I have", BLURB, 12, False),
        ("My Library", BLURB, 12, False),
        ("point_horror", BLURB, 12, False),
        ("bb.political.w", BLURB, 12, False),
        ("ala-most-challenged-w", BLURB, 12, False),
        # A hyphen or a full stop inside a real title is not a slug.
        ("Twentieth-century poets", BLURB, 12, True),
        ("St. Louis in fiction", BLURB, 12, True),
    ],
)
def test_is_showcase_candidate(name, blurb, item_count, expected):
    assert is_showcase_candidate(name, blurb, item_count) is expected


def test_blurb_drops_descriptions_too_short_to_describe():
    assert lists_landing._blurb(SimpleNamespace(description="September list")) == ""
    assert lists_landing._blurb(SimpleNamespace(description=None)) == ""
    assert lists_landing._blurb(SimpleNamespace(description=f"<h2>{BLURB}</h2>")) == BLURB


def test_pick_featured_rotates_by_day():
    pool = list(range(6))
    today = lists_landing.pick_featured(pool, date(2026, 12, 1))
    assert len(today) == lists_landing.FEATURED_PER_DAY
    assert set(today) <= set(pool)
    assert lists_landing.pick_featured(pool, date(2026, 12, 1)) == today
    week = {tuple(lists_landing.pick_featured(pool, date(2026, 12, d))) for d in range(1, 8)}
    assert len(week) > 1
    assert lists_landing.pick_featured([1], date(2026, 12, 1)) == [1]


def card(key, **overrides):
    return {
        "key": key,
        "name": f"List {key}",
        "blurb": BLURB,
        "owner_key": "/people/ada",
        "owner_name": "Ada",
        "item_count": 12,
        "counts": {"books": 12, "authors": 0, "subjects": 0, "other": 0},
        "covers": [{"url": "/cover.jpg", "title": "A book", "author": "Ann Author", "href": "/works/OL1W"}],
    } | overrides


@pytest.fixture
def sections(monkeypatch):
    monkeypatch.setattr(lists_landing, "get_featured_cards", lambda: [card("/lists/OL1L")])
    monkeypatch.setattr(lists_landing, "get_showcase_cards", lambda: [card("/lists/OL2L")])


def test_landing_context_for_a_visitor(sections):
    context = lists_landing.landing_context(None)
    assert context["user_key"] is None
    assert context["your_lists"] == []
    assert [c["key"] for c in context["showcase"]] == ["/lists/OL2L"]


def test_landing_context_survives_a_failing_section(sections, monkeypatch):
    def broken():
        raise RuntimeError("solr is down")

    monkeypatch.setattr(lists_landing, "get_showcase_cards", broken)
    context = lists_landing.landing_context(None)
    assert context["showcase"] == []
    assert [c["key"] for c in context["featured"]] == ["/lists/OL1L"]


class FakeSite:
    def __init__(self, lists):
        self.lists = {lst.key: lst for lst in lists}
        self.queries = []
        self.fetched = []

    def things(self, query):
        self.queries.append(query)
        newest = sorted(self.lists.values(), key=lambda lst: lst.last_modified, reverse=True)
        return [lst.key for lst in newest[: query["limit"]]]

    def get_many(self, keys):
        self.fetched += keys
        return [self.lists[key] for key in keys]


def fake_lists(n):
    return [SimpleNamespace(key=f"/people/ada/lists/OL{i}L", name=f"List {i}", seeds=[1] * i, last_modified=i) for i in range(1, n + 1)]


@pytest.fixture
def fake_site():
    def install(lists):
        fake = FakeSite(lists)
        tokens.append(lists_landing.site.set(fake))
        return fake

    tokens = []
    yield install
    for token in reversed(tokens):
        lists_landing.site.reset(token)


@pytest.mark.parametrize(("n", "queries"), [(2, 0), (7, 1)])
def test_your_lists_fetches_only_the_lists_shown(fake_site, n, queries):
    lists = fake_lists(n)
    fake = fake_site(lists)
    user = SimpleNamespace(key="/people/ada", _get_lists_cached=lambda: [lst.key for lst in lists])
    shown, count = lists_landing._your_lists(user)
    assert count == n
    assert [c["key"] for c in shown] == [lst.key for lst in reversed(lists)][: lists_landing.YOUR_LISTS_LIMIT]
    assert len(fake.queries) == queries
    assert len(fake.fetched) == len(shown)


@pytest.fixture
def request_context(request_context_fixture, monkeypatch):
    request_context_fixture(lang="en")
    monkeypatch.setitem(get_jinja_env().globals, "icon", lambda *args, **kwargs: "")


def render(**overrides):
    context = {"user_key": None, "your_lists": [], "your_count": 0, "featured": [], "showcase": []} | overrides
    return BeautifulSoup(render_jinja_template("lists/home.html.jinja", **context), "html.parser")


def headings(page):
    return [h2.get_text(strip=True) for h2 in page.select("h2")]


def test_page_for_a_visitor_offers_a_list_of_their_own(request_context):
    page = render(featured=[card("/lists/OL1L")], showcase=[card("/lists/OL2L", name="<b>Rivers</b>")])
    assert headings(page) == ["Your lists", "Featured lists from readers", "More from the community", "Looking for something else?"]
    assert not page.select_one(".lists-home-mine__list")
    assert page.select_one('.lists-home-mine ol-button[href="/account/lists/add"]')
    assert page.select_one('a[href="/lists/OL2L"]').get_text() == "<b>Rivers</b>"
    assert page.select_one('form[action="/search/lists"] input[name="q"]')
    assert page.select_one('form[action="/search/lists"] button[type="submit"]')["aria-label"] == "Search"


def test_page_lists_your_lists_beside_the_header(request_context):
    page = render(user_key="/people/ada", your_lists=[card("/people/ada/lists/OL9L")], your_count=7, featured=[card("/lists/OL1L")])
    assert page.select_one('.lists-home-mine a[href="/people/ada/lists/OL9L"]')
    assert page.select_one('a.ol-section__link[href="/people/ada/lists"]')
    assert page.select_one(".lists-home-mine .ol-section__link").get_text(strip=True) == "See all 7"


def test_page_offers_to_manage_lists_when_all_of_them_are_shown(request_context):
    page = render(user_key="/people/ada", your_lists=[card("/people/ada/lists/OL9L")], your_count=1)
    assert page.select_one(".lists-home-mine .ol-section__link").get_text(strip=True) == "Manage"


def test_page_tells_a_member_with_no_lists_how_to_start(request_context):
    page = render(user_key="/people/ada")
    assert "You haven't made a list yet." in page.select_one(".lists-home-mine").get_text()
    assert not page.select_one(".lists-home-mine .ol-section__link")


@pytest.mark.parametrize(("section", "item"), [("featured", ".lists-home-card"), ("showcase", ".list-row")])
def test_card_covers_link_to_their_books_and_name_them_on_hover(request_context, section, item):
    page = render(**{section: [card("/lists/OL1L")]})
    cover = page.select_one(f"{item} ol-book-cover")
    assert cover["href"] == "/works/OL1W"
    assert (cover["book-title"], cover["authors"]) == ("A book", "Ann Author")
    assert not cover.has_attr("no-tip")
    assert page.select_one(f"{item} .list-summary__count").get_text(strip=True) == "12 books"


def fake_seed(n, has_cover):
    cover = SimpleNamespace(url=lambda size: f"/cover{n}-{size}.jpg") if has_cover else None
    document = SimpleNamespace(get_authors=lambda: [SimpleNamespace(name="Ann Author")])
    return SimpleNamespace(type="work", title=f"Book {n}", url=f"/works/OL{n}W", document=document, get_cover=lambda: cover)


def test_books_without_covers_fill_the_card_after_those_with_them():
    seeds = [fake_seed(1, False), fake_seed(2, True), fake_seed(3, False), fake_seed(4, False)]
    lst = SimpleNamespace(get_seeds=lambda: seeds)
    covers = lists_landing._covers(lst)
    assert [(c["title"], c["url"]) for c in covers] == [("Book 2", "/cover2-M.jpg"), ("Book 1", ""), ("Book 3", "")]


def test_a_row_with_few_books_keeps_three_cover_slots(request_context):
    page = render(showcase=[card("/lists/OL1L")])
    row = page.select_one(".list-row__covers")
    assert len(row.select("ol-book-cover")) == 1
    assert len(row.select(".list-row__empty")) == 2


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Buy cheap essays at https://example.test today", True),
        ("Visit www.example.test for more", True),
        ("Order from bestessays.com now", True),
        (BLURB, False),
        ("St. Louis in fiction, from Twain to Franzen.", False),
    ],
)
def test_has_web_address(text, expected):
    assert lists_landing.has_web_address(text) is expected


def gate_list(owner, description=BLURB, blocked=False):
    account = SimpleNamespace(is_blocked=lambda: blocked)
    return SimpleNamespace(
        key=f"/people/{owner}/lists/OL1L",
        name="A year in the garden",
        description=description,
        seeds=[1] * 12,
        get_owner=lambda: SimpleNamespace(get_account=lambda: account),
    )


def test_showcase_skips_blocked_owners_and_lists_that_link_off_site(fake_site, monkeypatch):
    lists = [gate_list("spammer", blocked=True), gate_list("seller", description=f"{BLURB} See https://example.test"), gate_list("ada")]
    fake_site(lists)
    monkeypatch.setattr(lists_landing, "run_solr_query", lambda *args, **kwargs: SimpleNamespace(docs=[{"key": lst.key} for lst in lists]))
    monkeypatch.setattr(lists_landing, "_preload", lambda lists: None)
    monkeypatch.setattr(lists_landing, "build_card", lambda lst: lst.key)
    assert lists_landing._gated_cards(3) == ["/people/ada/lists/OL1L"]


def test_showcase_takes_one_list_per_owner_but_every_ownerless_list(fake_site, monkeypatch):
    lists = [gate_list("ada"), gate_list("ada"), gate_list("x"), gate_list("x")]
    lists[1].key = "/people/ada/lists/OL2L"
    lists[2].key, lists[3].key = "/lists/OL3L", "/lists/OL4L"
    for lst in lists[2:]:
        lst.get_owner = lambda: None
    fake_site(lists)
    monkeypatch.setattr(lists_landing, "run_solr_query", lambda *args, **kwargs: SimpleNamespace(docs=[{"key": lst.key} for lst in lists]))
    monkeypatch.setattr(lists_landing, "_preload", lambda lists: None)
    monkeypatch.setattr(lists_landing, "build_card", lambda lst: lst.key)
    assert lists_landing._gated_cards(4) == ["/people/ada/lists/OL1L", "/lists/OL3L", "/lists/OL4L"]


@pytest.mark.parametrize(("section", "item"), [("featured", ".lists-home-card"), ("showcase", ".list-row")])
def test_card_links_to_its_owner(request_context, section, item):
    page = render(**{section: [card("/lists/OL1L", owner_name="<i>Ada</i>")]})
    by = page.select_one(f"{item} .list-summary__by")
    assert by.get_text() == "By <i>Ada</i>"
    assert by.select_one("a.list-summary__owner")["href"] == "/people/ada"


def test_showcase_sort_shuffles_by_day_and_favours_recent_edits():
    sort = lists_landing.showcase_sort(date(2026, 12, 1))
    assert sort.endswith(" desc")
    assert "random_20261201" in sort
    assert "last_modified" in sort
    assert "scale(" not in sort
    assert lists_landing.showcase_sort(date(2026, 12, 2)) != sort


def test_showcase_stops_fetching_once_full(fake_site, monkeypatch):
    lists = [gate_list(f"owner{i}") for i in range(lists_landing.CANDIDATE_BATCH * 3)]
    for i, lst in enumerate(lists):
        lst.key = f"/people/owner{i}/lists/OL1L"
    fake = fake_site(lists)
    monkeypatch.setattr(lists_landing, "run_solr_query", lambda *args, **kwargs: SimpleNamespace(docs=[{"key": lst.key} for lst in lists]))
    monkeypatch.setattr(lists_landing, "_preload", lambda lists: None)
    monkeypatch.setattr(lists_landing, "build_card", lambda lst: lst.key)
    assert len(lists_landing._gated_cards(3)) == 3
    assert len(fake.fetched) == lists_landing.CANDIDATE_BATCH


def test_page_ends_with_another_search(request_context):
    page = render(showcase=[card("/lists/OL2L")])
    forms = page.select('form[role="search"][action="/search/lists"]')
    assert len(forms) == 2
    assert forms[-1]["aria-labelledby"] == "lists-search-more"
    assert page.select_one("#lists-search-more").get_text(strip=True) == "Looking for something else?"


def test_only_the_owner_gets_edit_and_delete_and_covers_open_the_list(request_context):
    card = {
        "key": "/people/ana/lists/OL1L",
        "name": "Rivers & seas",
        "blurb": "",
        "owner_key": "/people/ana",
        "owner_name": "Ana",
        "counts": {"books": 1, "authors": 0, "subjects": 0, "other": 0},
        "covers": [{"url": "/c.jpg", "title": "A book", "author": "", "href": "/works/OL1W"}],
        "modified": "today",
        "edit_url": "/people/ana/lists/OL1L/edit",
    }

    def hrefs(is_owner):
        html = render_jinja_template("lists/user_lists.html.jinja", cards=[card], is_owner=is_owner, activity_html="")
        soup = BeautifulSoup(html, "html.parser")
        return [el["href"] for el in soup.select("[href]")], soup.select_one(".user-lists__delete")

    links, delete = hrefs(is_owner=True)
    assert links == ["/people/ana/lists/OL1L", "/people/ana/lists/OL1L/edit"]
    assert delete["data-list-key"] == "/people/ana/lists/OL1L"
    assert hrefs(is_owner=False) == (["/people/ana/lists/OL1L"], None)


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ([], "0 books"),
        (["/works/OL1W"], "1 book"),
        (["/works/OL1W", "/books/OL1M"], "2 books"),
        (["/authors/OL1A"], "1 author"),
        (["subject:rivers", "place:paris"], "2 subjects"),
        (["/works/OL1W", "/books/OL1M", "/authors/OL1A"], "2 books, 1 author"),
        (["/works/OL1W", "subject:rivers", "time:1900s"], "1 book, 2 subjects"),
        (["/authors/OL1A", "subject:rivers"], "2 items"),
        (["/works/OL1W", "/authors/OL1A", "subject:rivers"], "3 items"),
        (["/works/OL1W", "/people/ada"], "2 items"),
    ],
)
def test_list_count_names_what_is_on_the_list(request_context, keys, expected):
    assert render_jinja_template("lists/list_count.html.jinja", counts=count_seeds(keys)) == expected
