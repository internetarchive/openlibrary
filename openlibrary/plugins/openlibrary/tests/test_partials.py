"""Tests for partials.py functionality."""

import json
from unittest.mock import AsyncMock, Mock, patch

import pytest
import web
from bs4 import BeautifulSoup
from pydantic import ValidationError

from infogami.utils import macro
from openlibrary.core import async_cache
from openlibrary.core.fulltext import FulltextRow, Snippet
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.vendors import betterworldbooks_fmt
from openlibrary.plugins.openlibrary import code, home_genres  # noqa: F401  # code.setup() imports partials; import it first
from openlibrary.plugins.openlibrary.partials import (
    AffiliateOffer,
    AffiliateStoreBuildContext,
    BookPageListsPartial,
    CarouselCardPartial,
    CarouselLoadMoreParams,
    CarouselPartial,
    HomeGenreParams,
    HomeGenrePartial,
    LazyCarouselParams,
    NearbyBooksParams,
    NearbyBooksPartial,
    ReadingGoalProgressPartial,
    _carousel_card_book,
    _carousel_card_format,
    _resolve_carousel_card_cover_url,
    _solr_query_to_subject_key,
    add_carousel_availability,
    build_nearby_books_placeholder_config,
    build_stores,
    gather_lazy_carousel_data_async,
    gather_nearby_books_async,
    get_carousel_card_data,
    normalize_carousel_layout,
    query_carousel,
)
from openlibrary.plugins.upstream import utils
from openlibrary.plugins.upstream.loan_status import LoanStatus
from openlibrary.plugins.upstream.yearly_reading_goals import YearlyGoal
from openlibrary.plugins.worksearch.results import build_fulltext_hits
from openlibrary.plugins.worksearch.subjects import SubjectEngine
from openlibrary.utils.solr import Solr


class TestQueryCarousel:
    @pytest.fixture(autouse=True)
    def language_catalog(self, monkeypatch, request_context_fixture):
        request_context_fixture(lang="en")
        monkeypatch.setattr(
            utils,
            "get_languages",
            lambda: {marc: web.storage(code=marc, identifiers={"iso_639_1": [iso]}) for iso, marc in (("en", "eng"), ("fr", "fre"), ("hi", "hin"))},
        )
        utils.convert_iso_to_marc.cache_clear()
        yield
        utils.convert_iso_to_marc.cache_clear()

    @pytest.mark.parametrize(
        ("lang", "language_filter"),
        [("fr", " language:fre"), ("en", " language:eng"), (None, " language:eng"), ("", " language:eng"), ("hi", ""), ("unknown", "")],
    )
    @pytest.mark.parametrize("fallback", [True, False])
    def test_language_filter_and_fallback(self, lang, language_filter, fallback):
        html = query_carousel("subject:mystery", user_lang_only=True, fallback=fallback, lang=lang, safe_mode=False)
        soup = BeautifulSoup(html, "lxml")
        config = json.loads(soup.select_one(".lazy-carousel")["data-config"])
        assert config["query"] == "subject:mystery" + language_filter
        expected_fallback = ("subject:mystery" if language_filter else None) if fallback else False
        assert config["fallback"] == expected_fallback
        assert bool(soup.select_one(".lazy-carousel-fallback")) == bool(fallback and language_filter)

    def test_language_is_explicit_and_no_templetor_is_called(self, monkeypatch, request_context_fixture):
        request_context_fixture(lang="fr")
        monkeypatch.setattr(web, "ctx", web.storage(lang="LEFTOVER"))
        monkeypatch.setattr(web.template.Template, "globals", {})

        html = query_carousel("subject:mystery", user_lang_only=True, lang="en")
        config = json.loads(BeautifulSoup(html, "lxml").select_one(".lazy-carousel")["data-config"])
        assert "language:eng" in config["query"]
        assert "language:fre" not in config["query"]
        assert "LEFTOVER" not in html

    def test_options_and_escaping(self):
        title = '<img src=x onerror="alert(1)"> & Mysteries'
        query = 'subject:"Mystery & Crime"'
        url = '/collections/mystery?title="Mystery"&sort=old'
        html = query_carousel(
            query,
            title=title,
            sort="old",
            key="mysteries",
            limit=6,
            search=True,
            has_fulltext_only=False,
            url=url,
            layout="grid",
            fallback=True,
            safe_mode=False,
            lang="fr",
        )
        soup = BeautifulSoup(html, "lxml")
        assert json.loads(soup.select_one(".lazy-carousel")["data-config"]) == {
            "query": query,
            "title": title,
            "sort": "old",
            "key": "mysteries",
            "limit": 6,
            "search": True,
            "has_fulltext_only": False,
            "url": url,
            "layout": "grid",
            "fallback": None,
        }
        assert soup.select_one("h2").get_text(strip=True) == title
        assert soup.find("img") is None

    def test_defaults(self):
        html = query_carousel("subject:mystery")
        config = json.loads(BeautifulSoup(html, "lxml").select_one(".lazy-carousel")["data-config"])
        assert config == {
            "query": 'subject:mystery -subject:"content_warning:cover"',
            "sort": "new",
            "key": "",
            "limit": 20,
            "search": False,
            "has_fulltext_only": True,
            "layout": "ol-carousel",
            "fallback": False,
        }

    @pytest.mark.parametrize("macro_name", ["QueryCarousel", "ListCarousel"])
    @pytest.mark.parametrize("layout", ["ol-carousel", "carousel", "grid"])
    def test_legacy_wrappers_match_direct_call(self, render_template, macro_name, layout):
        macro.load_macros("openlibrary", lazy=True)
        query = "/people/openlibrary/lists/OL1L"
        options = {"title": "Mystery & Crime", "limit": 6, "layout": layout, "safe_mode": False}
        if macro_name == "QueryCarousel":
            options.update(user_lang_only=True, fallback=True)
        rendered = web.template.Template.globals["macros"][macro_name](query, **options)
        assert str(rendered).strip() == query_carousel(query, lang="en", **options).strip()


HORROR = {
    "name": "Horror",
    "slug": "horror",
    "query": "(horror* OR fiction_horror*)",
    "kind": "genre",
    "work_count": 1,
    "readable_count": 1,
    "subgenres": [
        {
            "name": "Gothic",
            "slug": "gothic",
            "query": "gothic_fiction*",
            "work_count": 543,
            "readable_count": 249,
            "readable_by_language": {"eng": 222, "fre": 23, "jpn": 3},
        },
        {
            "name": "Psychological",
            "slug": "psychological",
            "query": "psychological_fiction*",
            "work_count": 62,
            "readable_count": 36,
            "readable_by_language": {"eng": 37, "fre": 20, "jpn": 4},
        },
    ],
}


class TestHomeGenreNarrow:
    """A subgenre row is books in both the genre and the subgenre."""

    def narrow(self, subgenre=None, sort="trending"):
        params = LazyCarouselParams(query="stale", genre="horror", subgenre=subgenre, sort=sort, safe_mode=False)
        with (
            patch("openlibrary.plugins.openlibrary.partials.get_request_lang", return_value=None),
            patch("openlibrary.plugins.openlibrary.home_genres.user_language_clause", return_value=""),
        ):
            return HomeGenrePartial.narrow(params, HORROR)

    def test_genre_row_is_titled_for_its_sort(self):
        params = self.narrow()
        assert params.query == "subject_key:(horror* OR fiction_horror*)"
        assert params.subgenre is None
        assert params.title == "Trending in Horror"
        assert self.narrow(sort="new").title == "Newest in Horror"
        assert self.narrow(sort="rating").title == "Top rated in Horror"

    def test_subgenre_row_is_scoped_to_its_genre(self):
        params = self.narrow("gothic")
        assert params.query == "subject_key:(horror* OR fiction_horror*) AND subject_key:gothic_fiction*"
        assert "gothic_fiction" in params.url
        assert "horror" in params.url
        assert params.title == "Gothic"
        assert self.narrow("gothic", sort="new").title == "Gothic"

    def test_every_row_links_with_the_shelf_sort(self):
        """A subgenre row's link follows the shelf's sort."""
        for subgenre in (None, "gothic"):
            params = self.narrow(subgenre, sort="rating")
            assert "sort=rating" in params.url
            assert "sort=trending" not in params.url

    def test_featured_stack_rows_say_only_their_order(self):
        """The Featured shelf's main row is Trending, not "Trending in Featured"."""
        featured = home_genres.FEATURED
        with patch("openlibrary.plugins.openlibrary.home_genres.user_language_clause", return_value=" language:eng"):
            params = HomeGenrePartial.narrow(LazyCarouselParams(query="stale", genre="trending", sort="trending", safe_mode=False), featured)
        assert params.query == f"{featured['query']} language:eng"
        assert "language%3Aeng" in params.url
        assert params.title == "Trending"
        assert [link["href"] for link in HomeGenrePartial.jump_links(featured, featured["subgenres"])] == [
            "#genre-featured-whats-new",
            "#genre-featured-books-we-love",
            "#genre-featured-classics",
            "#genre-featured-most-wanted",
        ]

    def test_featured_rows_keep_their_own_sort(self):
        """Most wanted is ordered by want-to-read counts, in its row and in its "See all" link."""
        featured = home_genres.FEATURED
        row = HomeGenrePartial.row(featured, featured["subgenres"][3])
        assert (row.key, row.sort, row.title) == ("genre-featured-most-wanted", "want_to_read", "Most wanted")
        with patch("openlibrary.plugins.openlibrary.home_genres.user_language_clause", return_value=""):
            params = HomeGenrePartial.narrow(row.model_copy(update={"safe_mode": False}), featured)
        assert params.query == "want_to_read_count:[10 TO *]"
        assert params.url == "/search?q=want_to_read_count%3A%5B10+TO+%2A%5D&has_fulltext=true&sort=want_to_read"

    def test_unknown_subgenre_falls_back_to_the_genre(self):
        params = self.narrow("romance")
        assert params.query == "subject_key:(horror* OR fiction_horror*)"
        assert params.subgenre is None

    def test_jump_links_go_to_the_subgenre_rows(self):
        assert HomeGenrePartial.jump_links(HORROR, HORROR["subgenres"]) == [
            {"name": "Gothic", "href": "#genre-horror-gothic"},
            {"name": "Psychological", "href": "#genre-horror-psychological"},
        ]

    def test_curated_subgenre_names_are_translated(self):
        """Vocabulary names pass through; curated ones (scripts/generate_home_genres.py) are localized."""
        with patch.object(home_genres, "subgenre_labels", return_value={"gothic": "Gothique"}):
            assert [link["name"] for link in HomeGenrePartial.jump_links(HORROR, HORROR["subgenres"])] == ["Gothique", "Psychological"]
            assert self.narrow("gothic").title == "Gothique"
            assert HomeGenrePartial.row(HORROR, HORROR["subgenres"][0]).title == "Gothique"


class TestCarouselLabel:
    """The label names the carousel region for screen readers."""

    @pytest.fixture(autouse=True)
    def setup_context(self, request_context_fixture):
        request_context_fixture(lang="en")

    @pytest.mark.parametrize(("title", "label"), [("More by this author", "More by this author"), (None, "Books"), ("", "Books")])
    def test_label_is_the_title_or_books(self, title, label):
        html = render_jinja_template(
            "books/custom_carousel.html.jinja",
            show=True,
            title=title,
            url=None,
            key="",
            config_json="{}",
            cards=[],
            count=None,
            shelf=None,
            layout="ol-carousel",
        )
        assert f' label="{label}" ' in html


class TestHomeGenreShelf:
    """One request renders the header, the loaded genre row and a lazy placeholder per subgenre."""

    @pytest.fixture(autouse=True)
    def setup_context(self, request_context_fixture):
        request_context_fixture(lang="en")

    async def shelf(self, genre=HORROR, marc=None):
        render = AsyncMock(return_value={"partials": "<ol-carousel></ol-carousel>"})
        with (
            patch("openlibrary.plugins.openlibrary.home_genres.find_genre", return_value=genre),
            patch("openlibrary.plugins.openlibrary.home_genres.language_marc", return_value=marc),
            patch("openlibrary.plugins.openlibrary.home_genres.user_language_clause", return_value=""),
            patch.object(CarouselPartial, "generate_async", render),
        ):
            html = (await HomeGenrePartial.generate_async(HomeGenreParams(genre=genre["slug"])))["partials"]
        return html, render.call_args.args[0]

    @pytest.mark.asyncio
    async def test_genre_row_is_rendered_and_subgenre_rows_are_lazy(self):
        html, row = await self.shelf()
        assert (row.genre, row.subgenre, row.key, row.layout, row.sort, row.see_all) == (
            "horror",
            None,
            "genre-horror",
            "ol-carousel",
            "trending",
            True,
        )
        assert "<ol-carousel></ol-carousel>" in html
        assert 'class="lazy-carousel-loaded"' in html
        assert html.count('class="lazy-carousel"') == 2

    @pytest.mark.asyncio
    async def test_thin_subgenre_rows_are_dropped_for_the_users_language(self):
        """Filtered to Japanese, Horror's subgenres have 3 and 4 books: no lazy rows, no jump links."""
        html, _row = await self.shelf(marc="jpn")
        assert html.count('class="lazy-carousel"') == 0
        assert "genre-shelf__jump-link" not in html
        html, _row = await self.shelf(marc="fre")
        assert html.count('class="lazy-carousel"') == 2
        assert 'data-sort="trending"' in html
        assert html.count("genre-shelf__sort") == 1
        assert 'class="genre-shelf__sort" label="Sort by" heading="Sort by" value="trending"' in html
        assert "carousel-sort" not in html
        assert html.count("carousel-skeleton__see-all") == 2
        assert 'id="genre-horror-gothic"' in html
        assert 'id="genre-horror-psychological"' in html
        assert "subgenre&#34;: &#34;gothic" in html or "subgenre&quot;: &quot;gothic" in html

    @pytest.mark.asyncio
    async def test_header_names_the_genre_and_links_to_its_rows(self):
        html, _row = await self.shelf()
        assert '<h2 class="genre-shelf__title">Horror</h2>' in html
        assert 'href="#genre-horror-gothic"\n                               data-ol-link-track="BrowseStacks|JumpTo|genre-horror-gothic">Gothic</a>' in html
        assert 'data-ol-link-track="BrowseStacks|JumpTo|genre-horror-psychological">Psychological</a>' in html
        assert "Browse all" not in html
        assert html.index("genre-shelf__header") < html.index("genre-shelf__sort") < html.index("lazy-carousel-loaded")

    @pytest.mark.asyncio
    async def test_featured_shelf_has_no_sort_but_has_rows(self):
        html, _row = await self.shelf(home_genres.FEATURED)
        assert 'data-genre="featured"' in html
        assert "genre-shelf__sort" not in html
        assert 'data-ol-link-track="BrowseStacks|JumpTo|genre-featured-whats-new">What&#39;s new</a>' in html
        assert html.count('id="genre-featured-') == 4

    @pytest.mark.asyncio
    async def test_unknown_genre_is_empty(self):
        with patch("openlibrary.plugins.openlibrary.home_genres.find_genre", return_value=None):
            assert await HomeGenrePartial.generate_async(HomeGenreParams(genre="nope")) == {"partials": ""}


class TestCarouselCardBook:
    def test_edition_takes_the_works_byline_and_year(self):
        work = {
            "key": "/works/OL1W",
            "author_name": ["Robert A. Heinlein"],
            "first_publish_year": 1959,
            "editions": {"docs": [{"key": "/books/OL1M", "title": "Starship Troopers"}]},
        }
        card = _carousel_card_book(work)
        assert card.key == "/books/OL1M"
        assert card.work_key == "/works/OL1W"
        assert card.author_name == ["Robert A. Heinlein"]
        assert card.first_publish_year == 1959

    def test_work_without_editions_is_its_own_card(self):
        work = {"key": "/works/OL1W", "author_name": ["A"], "first_publish_year": 2000}
        card = _carousel_card_book(work)
        assert card.key == "/works/OL1W"
        assert card.author_name == ["A"]
        assert "work_key" not in card


class TestCarouselCardCoverUrl:
    def test_solr_doc_uses_its_first_ia_identifier(self):
        book = _carousel_card_book({"key": "/works/OL1W", "title": "T", "ia": ["firstscan00", "secondscan00"]})
        assert _resolve_carousel_card_cover_url(book) == (
            "//covers.openlibrary.org/b/ia/firstscan00-M.jpg?default=https://openlibrary.org/static/images/icons/avatar_book.png"
        )

    def test_subject_work_uses_its_whole_ia_identifier(self):
        work = SubjectEngine.work_wrapper({"key": "/works/OL55532W", "title": "The three sisters", "edition_count": 3, "ia": ["threesistersdram00chek"]})
        assert work.ia == "threesistersdram00chek"
        assert _resolve_carousel_card_cover_url(_carousel_card_book(work)) == (
            "//covers.openlibrary.org/b/ia/threesistersdram00chek-M.jpg?default=https://openlibrary.org/static/images/icons/avatar_book.png"
        )

    def test_cover_id_is_used_before_ia(self):
        work = SubjectEngine.work_wrapper({"key": "/works/OL1W", "title": "T", "edition_count": 1, "cover_i": 123, "ia": ["somescan00"]})
        assert _resolve_carousel_card_cover_url(_carousel_card_book(work)) == "//covers.openlibrary.org/b/id/123-M.jpg"


class TestCarouselCardFormat:
    def test_librivox_book_is_audio(self):
        assert _carousel_card_format({"key": "/books/OL1M", "id_librivox": ["123"], "ebook_access": "public"}) == "audio"

    def test_ia_scan_is_read_on_the_web(self):
        assert _carousel_card_format({"key": "/books/OL1M", "ia": ["foo"], "ebook_access": "public"}) == "web"

    def test_book_without_a_provider_has_no_format(self):
        assert _carousel_card_format({"key": "/books/OL1M"}) == ""


def _learn_more() -> LoanStatus:
    return LoanStatus.build({"key": "/books/OL1M"}, user=None, lending_state="locate")


class TestCarouselLayout:
    @pytest.mark.parametrize(("layout", "expected"), [("grid", "grid"), ("ol-carousel", "ol-carousel"), ("carousel", "ol-carousel"), (None, "ol-carousel")])
    def test_anything_but_grid_is_an_ol_carousel(self, layout, expected):
        assert normalize_carousel_layout(layout) == expected

    def test_params_take_the_legacy_slick_layout_as_ol_carousel(self):
        assert LazyCarouselParams(layout="carousel").layout == "ol-carousel"
        assert CarouselLoadMoreParams(queryType="SEARCH").layout == "ol-carousel"
        assert CarouselLoadMoreParams(queryType="SEARCH", layout="grid").layout == "grid"

    @pytest.mark.parametrize(("layout", "in_cover"), [("carousel", True), ("grid", False)])
    def test_loan_badge_goes_in_the_covers_overlay_slot(self, request_context_fixture, layout, in_cover):
        request_context_fixture(lang="en")
        book = web.storage(key="/books/OL1M", title="T", loan={"resource_type": "epub", "expiry": None, "loan_link": "/x"})
        with (
            patch("openlibrary.plugins.openlibrary.partials._carousel_card_loan_status", return_value=_learn_more()),
            patch("openlibrary.plugins.openlibrary.partials.shelf_button_for", return_value=""),
            patch("openlibrary.plugins.openlibrary.partials._carousel_card_format", return_value=""),
        ):
            data = get_carousel_card_data(book, False, layout, "loans", "/account/books", user=None)
        html = render_jinja_template("books/custom_carousel_card.html.jinja", **data)

        assert data["book_cover"] is in_cover
        assert ('<div class="loan-overlay-badge" slot="overlay">' in html) is in_cover
        assert "Not yet downloaded." in html

    @pytest.mark.parametrize(("layout", "size"), [("carousel", "small"), ("grid", "medium")])
    def test_the_card_sizes_and_names_its_call_to_action(self, request_context_fixture, layout, size):
        request_context_fixture(lang="en")
        book = web.storage(key="/books/OL1M", title="T")
        with (
            patch("openlibrary.plugins.openlibrary.partials._carousel_card_loan_status", return_value=_learn_more()),
            patch("openlibrary.plugins.openlibrary.partials.shelf_button_for", return_value=""),
            patch("openlibrary.plugins.openlibrary.partials._carousel_card_format", return_value=""),
        ):
            data = get_carousel_card_data(book, False, layout, "trending", "/", user=None)
        button = BeautifulSoup(render_jinja_template("books/custom_carousel_card.html.jinja", **data), "html.parser").select_one(".ol-macro-wrapper ol-button")

        assert (button["size"], button["data-ol-link-track"]) == (size, "BookCarousel|LearnMoreClick|trending")

    @pytest.mark.parametrize(
        ("authors", "label"),
        [(["Ann Leckie"], "Ancillary Justice by Ann Leckie"), (["A", "B"], "Ancillary Justice by A, B"), ([], "Ancillary Justice")],
    )
    def test_cover_label_is_one_translatable_string(self, request_context_fixture, authors, label):
        request_context_fixture(lang="en")
        book = web.storage(key="/books/OL1M", title="Ancillary Justice", author_name=authors)
        with (
            patch("openlibrary.plugins.openlibrary.partials._carousel_card_loan_status", return_value=_learn_more()),
            patch("openlibrary.plugins.openlibrary.partials.shelf_button_for", return_value=""),
            patch("openlibrary.plugins.openlibrary.partials._carousel_card_format", return_value=""),
            patch("openlibrary.plugins.openlibrary.partials._resolve_carousel_card_cover_url", return_value="https://covers.example/1-M.jpg"),
        ):
            data = get_carousel_card_data(book, False, "grid", "trending", "/", user=None)
        html = render_jinja_template("books/custom_carousel_card.html.jinja", **data)

        assert data["cover_label"] == label
        assert f'alt="{label}"' in html


class TestCarouselCardAvailability:
    def test_borrow_built_from_ebook_access_carries_the_waitlist_template(self, request_context_fixture):
        """load-availability.js swaps the template in when every copy is out; both keep the carousel's tracking."""
        request_context_fixture(lang="en")
        [book] = add_carousel_availability([{"key": "/books/OL1M", "title": "T", "ia": ["foo00bar"], "ebook_access": "borrowable"}])
        with patch("openlibrary.plugins.openlibrary.partials.shelf_button_for", return_value=""):
            data = get_carousel_card_data(web.storage(book), False, "ol-carousel", "trending", "/", user=None)
        soup = BeautifulSoup(render_jinja_template("books/custom_carousel_card.html.jinja", **data), "html.parser")

        borrow = soup.select_one(".ol-macro-wrapper a.cta-btn")
        assert borrow.get_text(strip=True) == "Borrow"
        assert borrow["data-ol-link-track"] == "BookCarousel|BorrowClick|trending"
        template = soup.select_one('template[data-ol-availability="waitlist"]')
        assert template["data-ol-load-availability"] == "foo00bar"
        waitlist = template.select_one("form.join-waitlist button")
        # bs4's get_text() skips the strings inside a <template>.
        assert waitlist.string == "Join Waitlist"
        assert waitlist["data-ol-link-track"] == "BookCarousel|JoinWaitlistClick|trending"

    def test_print_disabled_patrons_card_carries_only_special_access(self, request_context_fixture):
        request_context_fixture(lang="en")
        [book] = add_carousel_availability([{"key": "/books/OL1M", "title": "T", "ia": ["foo00bar"], "ebook_access": "borrowable"}])
        reader = Mock(is_printdisabled=Mock(return_value=True))
        with patch("openlibrary.plugins.openlibrary.partials.shelf_button_for", return_value=""):
            data = get_carousel_card_data(web.storage(book), False, "ol-carousel", "trending", "/", user=reader)
        soup = BeautifulSoup(render_jinja_template("books/custom_carousel_card.html.jinja", **data), "html.parser")

        assert soup.select_one(".ol-macro-wrapper a.cta-btn").get_text(strip=True) == "Borrow"
        assert [t["data-ol-availability"] for t in soup.select("template")] == ["specialaccess"]


class TestSolrQueryToSubjectKey:
    """Tests for _solr_query_to_subject_key conversion."""

    def test_subject_key_format(self):
        """Test subject_key: format conversion."""
        assert _solr_query_to_subject_key("subject_key:science") == "/subjects/science"

    def test_person_key_format(self):
        """Test person_key: format conversion."""
        assert _solr_query_to_subject_key("person_key:harry_potter") == "/subjects/person:harry_potter"

    def test_place_key_format(self):
        """Test place_key: format conversion."""
        assert _solr_query_to_subject_key("place_key:france") == "/subjects/place:france"

    def test_time_key_format(self):
        """Test time_key: format conversion."""
        assert _solr_query_to_subject_key("time_key:19th_century") == "/subjects/time:19th_century"

    def test_subject_seed_format(self):
        """Test subject: format conversion."""
        assert _solr_query_to_subject_key("subject:science") == "/subjects/science"

    def test_already_in_correct_format(self):
        """Test /subjects/ format passes through."""
        assert _solr_query_to_subject_key("/subjects/science") == "/subjects/science"

    def test_invalid_format_raises_error(self):
        """Test invalid format raises ValueError."""
        with pytest.raises(ValueError, match="Unable to convert query to subject key"):
            _solr_query_to_subject_key("invalid:format")


def _solr_result(docs):
    result = Mock()
    result.docs = docs
    return result


# Bypass the async cache so results don't leak between tests.
_gather_nearby_books = gather_nearby_books_async.__wrapped__


class TestGatherNearbyBooksAsync:
    """Tests for the "Nearby Books" (DDC shelf-adjacency) Solr queries."""

    @pytest.mark.asyncio
    async def test_returns_empty_when_work_has_no_ddc_sort(self):
        mock_solr = Mock()
        mock_solr.escape = Solr.escape
        mock_solr.select_async = AsyncMock(return_value=_solr_result([{"key": "/works/OL1W"}]))

        with patch("openlibrary.plugins.worksearch.search.get_solr", return_value=mock_solr):
            docs = await _gather_nearby_books("/works/OL1W", language=None, limit=20)

        assert docs == []
        mock_solr.select_async.assert_awaited_once_with('key:"/works/OL1W"', fields=["ddc_sort"], rows=1, request_label="NEARBY_BOOKS_ANCHOR")

    @pytest.mark.asyncio
    async def test_failure_is_not_cached(self):
        await async_cache.cache.clear()
        mock_solr = Mock()
        mock_solr.escape = Solr.escape
        mock_solr.select_async = AsyncMock(side_effect=[RuntimeError("solr down"), _solr_result([{"key": "/works/OL1W"}])])

        with patch("openlibrary.plugins.worksearch.search.get_solr", return_value=mock_solr):
            assert await gather_nearby_books_async("/works/OL1W", None, 20) is None
            assert await gather_nearby_books_async("/works/OL1W", None, 20) == []
            assert await gather_nearby_books_async("/works/OL1W", None, 20) == []

        assert mock_solr.select_async.await_count == 2

    @pytest.mark.asyncio
    async def test_returns_empty_for_non_numeric_ddc_sort(self):
        """[Fic]/[E] etc. sort after every number and aren't a real shelf position."""
        mock_solr = Mock()
        mock_solr.escape = Solr.escape
        mock_solr.select_async = AsyncMock(return_value=_solr_result([{"ddc_sort": "[Fic]"}]))

        with patch("openlibrary.plugins.worksearch.search.get_solr", return_value=mock_solr):
            docs = await _gather_nearby_books("/works/OL1W", language=None, limit=20)

        assert docs == []

    @pytest.mark.asyncio
    async def test_returns_none_when_solr_fails(self):
        """None (unlike []) is not memoized, so a Solr blip isn't pinned for 5 minutes."""
        mock_solr = Mock()
        mock_solr.escape = Solr.escape
        mock_solr.select_async = AsyncMock(side_effect=RuntimeError("solr down"))

        with patch("openlibrary.plugins.worksearch.search.get_solr", return_value=mock_solr):
            docs = await _gather_nearby_books("/works/OL1W", language=None, limit=20)

        assert docs is None

    @pytest.mark.asyncio
    async def test_anchors_on_the_works_indexed_ddc_sort_with_strict_bounds(self):
        """The anchor is the work's own ddc_sort (fetched from Solr), not a
        value recomputed from whichever edition happens to be viewed."""
        mock_solr = Mock()
        mock_solr.escape = Solr.escape
        mock_solr.select_async = AsyncMock(
            side_effect=[
                _solr_result([{"ddc_sort": "813.54"}]),  # anchor
                _solr_result([{"key": "/works/OL2W"}]),  # exact
                _solr_result([{"key": "/works/OL3W"}]),  # before
                _solr_result([{"key": "/works/OL4W"}]),  # after
            ]
        )

        with patch("openlibrary.plugins.worksearch.search.get_solr", return_value=mock_solr):
            docs = await _gather_nearby_books("/works/OL1W", language="eng", limit=20)

        assert [d["key"] for d in docs] == ["/works/OL3W", "/works/OL2W", "/works/OL4W"]

        queries = [c.args[0] for c in mock_solr.select_async.call_args_list][1:]
        assert 'ddc_sort:"813.54"' in queries[0]
        assert 'ddc_sort:["000" TO "813.54"}' in queries[1]
        assert 'ddc_sort:{"813.54" TO "999.99999"]' in queries[2]
        assert all('-key:"/works/OL1W"' in q for q in queries)
        assert all('language:"eng"' in q for q in queries)
        assert all("content_warning:cover" in q for q in queries)
        assert all(" AND ebook_access:[borrowable TO *]" in q for q in queries)
        assert all("type:work" in q for q in queries)

    @pytest.mark.asyncio
    async def test_escapes_solr_syntax_in_params(self):
        mock_solr = Mock()
        mock_solr.escape = Solr.escape
        mock_solr.select_async = AsyncMock(return_value=_solr_result([]))

        with patch("openlibrary.plugins.worksearch.search.get_solr", return_value=mock_solr):
            await _gather_nearby_books('/works/OL1W" OR key:"', language=None, limit=20)

        assert mock_solr.select_async.call_args.args[0] == 'key:"/works/OL1W\\" OR key\\:\\""'


class TestLazyCarouselData:
    @pytest.mark.asyncio
    async def test_error_is_not_cached(self):
        await async_cache.cache.clear()
        search = AsyncMock(side_effect=[{"docs": [], "error": "solr down"}, {"docs": [{"key": "/works/OL1W"}]}])

        with patch("openlibrary.plugins.openlibrary.partials.work_search_async", search):
            args = ("subject:x", "new", 20, True, True)
            assert "error" in await gather_lazy_carousel_data_async(*args)
            assert await gather_lazy_carousel_data_async(*args) == {"docs": [{"key": "/works/OL1W"}]}
            assert await gather_lazy_carousel_data_async(*args) == {"docs": [{"key": "/works/OL1W"}]}

        assert search.await_count == 2

    @pytest.mark.asyncio
    async def test_availability_comes_from_ebook_access(self):
        """The row never waits on archive.org: Solr's ebook_access stands in, on the edition the card shows."""
        await async_cache.cache.clear()
        work = {
            "key": "/works/OL1W",
            "ebook_access": "borrowable",
            "ia": ["work_scan"],
            "editions": {"docs": [{"key": "/books/OL1M", "ebook_access": "public", "ia": ["edition_scan"]}]},
        }
        no_edition = {"key": "/works/OL2W", "ebook_access": "borrowable", "ia": ["other_scan"], "editions": {"docs": []}}
        search = AsyncMock(return_value={"docs": [work, no_edition]})

        with (
            patch("openlibrary.plugins.openlibrary.partials.work_search_async", search),
            patch("openlibrary.core.lending.get_availability_async", AsyncMock()) as live_availability,
        ):
            docs = (await gather_lazy_carousel_data_async("subject:y", "new", 20, True, True))["docs"]

        live_availability.assert_not_awaited()
        fields = search.call_args.kwargs["fields"].split(",")
        assert "ebook_access" in fields
        assert "availability" not in fields
        edition_availability = docs[0]["editions"]["docs"][0]["availability"]
        assert (edition_availability["identifier"], edition_availability["status"]) == ("edition_scan", "open")
        assert (docs[1]["availability"]["identifier"], docs[1]["availability"]["status"]) == ("other_scan", "borrow_available")


class TestNearbyBooksParams:
    @pytest.mark.parametrize(
        "params",
        [
            {"work_key": "/works/OL1W", "language": 'eng" OR title:*'},
            {"work_key": '/works/OL1W" OR key:"'},
            {"work_key": "/books/OL1M"},
            {"work_key": "/works/OL1W", "limit": 0},
            {"work_key": "/works/OL1W", "limit": 999},
        ],
    )
    def test_rejects_unsafe_or_out_of_range_params(self, params):
        with pytest.raises(ValidationError):
            NearbyBooksParams(**params)

    def test_accepts_valid_params(self):
        params = NearbyBooksParams(work_key="/works/OL1W", language="eng")
        assert params.limit == 20


class TestNearbyBooksPartial:
    @pytest.fixture(autouse=True)
    def setup_context(self, request_context_fixture):
        request_context_fixture(lang="en")

    @pytest.mark.asyncio
    async def test_generate_async_returns_empty_partial_when_no_neighbours(self):
        with patch(
            "openlibrary.plugins.openlibrary.partials.gather_nearby_books_async",
            AsyncMock(return_value=[]),
        ):
            params = Mock(work_key="/works/OL1W", language=None, limit=20)
            result = await NearbyBooksPartial.generate_async(params)

        assert result == {"partials": ""}

    @pytest.mark.asyncio
    async def test_generate_async_skips_solr_for_recognized_bots(self):
        with (
            patch("openlibrary.plugins.openlibrary.partials.is_recognized_bot", return_value=True),
            patch("openlibrary.plugins.openlibrary.partials.gather_nearby_books_async", AsyncMock()) as gather,
        ):
            params = Mock(work_key="/works/OL1W", language=None, limit=20)
            result = await NearbyBooksPartial.generate_async(params)

        gather.assert_not_awaited()
        assert result == {"partials": ""}

    @pytest.mark.asyncio
    async def test_generate_async_attaches_availability_from_ebook_access(self):
        """Raw Solr docs carry no lending state; the card's button needs it, and it must not wait on archive.org."""
        docs = [{"key": "/works/OL2W", "title": "Neighbour", "ia": ["neighbour"], "ebook_access": "borrowable"}]
        with (
            patch("openlibrary.plugins.openlibrary.partials.gather_nearby_books_async", AsyncMock(return_value=docs)),
            patch("openlibrary.core.lending.get_availability_async", AsyncMock()) as live_availability,
            patch("openlibrary.plugins.openlibrary.partials.get_book_carousel_data", return_value={}),
            patch("openlibrary.plugins.openlibrary.partials.get_current_user", return_value=None),
            patch("openlibrary.plugins.openlibrary.partials.render_jinja_template", return_value="<div/>"),
        ):
            params = Mock(work_key="/works/OL1W", language=None, limit=20)
            result = await NearbyBooksPartial.generate_async(params)

        live_availability.assert_not_awaited()
        assert docs[0]["availability"]["identifier"] == "neighbour"
        assert docs[0]["availability"]["from_ebook_access"] is True
        assert result == {"partials": "<div/>"}


class TestCarouselCardPartialSearch:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("published_in", "expected_fq"),
        [
            ("", None),
            ("1900-1920", ["publish_year:[1900 TO 1920]"]),
            ("not-a-range", None),
        ],
    )
    async def test_published_in_narrows_the_query(self, published_in, expected_fq):
        """The subject page's publishing-history chart filters SEARCH rows by year, as an fq beside q."""
        params = CarouselLoadMoreParams(queryType="SEARCH", q='subject:"a" OR subject:"b"', published_in=published_in)
        with patch("openlibrary.plugins.openlibrary.partials.work_search_async", AsyncMock(return_value={"docs": []})) as search:
            await CarouselCardPartial._do_search_query(params)

        query = search.await_args.args[0]
        assert query["q"] == 'subject:"a" OR subject:"b"'
        assert query.get("fq") == expected_fq

    @pytest.mark.asyncio
    async def test_load_more_does_not_wait_on_archive_org(self):
        params = CarouselLoadMoreParams(queryType="SEARCH", q="subject:a")
        with patch("openlibrary.plugins.openlibrary.partials.work_search_async", AsyncMock(return_value={"docs": []})) as search:
            await CarouselCardPartial._do_search_query(params)

        fields = search.await_args.kwargs["fields"].split(",")
        assert "availability" not in fields
        assert "ebook_access" in fields


def test_build_nearby_books_placeholder_config_targets_the_nearby_books_partial():
    config = build_nearby_books_placeholder_config("/works/OL1W", "eng")
    assert json.loads(config["lazy_config_json"]) == {"partial": "NearbyBooks", "work_key": "/works/OL1W", "language": "eng"}
    assert config["fallback"] is None
    # The skeleton stands in for NearbyBooksPartial's row and its unlinked heading.
    assert config["title_link"] is False


def _community_card(title: str) -> dict:
    """A card for a list with no owner, so the template needs no follow-button bridge."""
    return {
        "url": "/lists/OL1L",
        "showcase": {"title": title, "count": 2, "covers": [False]},
        "owner": None,
        "own_list": False,
        "is_public": False,
        "is_subscribed": 0,
    }


LISTS = [web.storage(key=f"/people/u/lists/OL{n}L", owner=None) for n in (1, 2, 3)]


class TestReadingGoalProgressPartial:
    """The async path renders the same component the sync path did."""

    @pytest.fixture(autouse=True)
    def setup_context(self, request_context_fixture):
        # gettext reads req_context.lang while rendering.
        request_context_fixture(lang="en")

    @pytest.mark.asyncio
    async def test_generate_async_renders_goal(self):
        goal = YearlyGoal(2026, 25, 10)
        with patch(
            "openlibrary.plugins.openlibrary.partials.get_reading_goals_async",
            new_callable=AsyncMock,
            return_value=goal,
        ) as mock_get:
            result = await ReadingGoalProgressPartial.generate_async("testuser", 2026)

        mock_get.assert_awaited_once_with("testuser", 2026)
        html = result["partials"]
        assert "reading-goal-progress__completed" in html
        assert "width: 40%" in html
        assert ">10</span>/<span" in html
        assert ">25</span>" in html

    @pytest.mark.asyncio
    async def test_generate_async_without_goal_renders_empty(self):
        with patch(
            "openlibrary.plugins.openlibrary.partials.get_reading_goals_async",
            new_callable=AsyncMock,
            return_value=None,
        ):
            result = await ReadingGoalProgressPartial.generate_async("testuser", 2026)

        assert '<div class="reading-goal-progress">' not in result["partials"]


class TestBookPageListsPartial:
    """The Jinja render must degrade the way the Templetor render did, not 500."""

    @pytest.fixture(autouse=True)
    def setup_context(self, request_context_fixture):
        # Set in the sync fixture, not inside the async test: pytest-asyncio runs
        # the coroutine in a copied context, so a token created there cannot be
        # reset by the fixture's teardown.
        request_context_fixture(lang="en")

    @pytest.mark.asyncio
    async def test_broken_card_is_skipped(self):
        good = _community_card("Fine list")
        with (
            patch("openlibrary.plugins.openlibrary.partials.get_lists_async", AsyncMock(return_value=LISTS)),
            patch.object(
                BookPageListsPartial,
                "get_list_card",
                new_callable=AsyncMock,
                side_effect=[good, AttributeError("'Thing' object has no attribute 'get_users_settings'"), good],
            ),
        ):
            result = await BookPageListsPartial.generate_async(workId="/works/OL1W", editionId="", user=None)

        assert result["hasLists"] is True
        html = result["partials"][0]
        assert html.count('class="list-follow-card"') == 2
        assert "Unable to render" not in html

    @pytest.mark.asyncio
    async def test_render_failure_keeps_old_fallback(self):
        with (
            patch("openlibrary.plugins.openlibrary.partials.get_lists_async", AsyncMock(return_value=LISTS)),
            patch.object(BookPageListsPartial, "get_list_card", new_callable=AsyncMock, return_value=_community_card("Fine list")),
            patch(
                "openlibrary.plugins.openlibrary.partials.render_jinja_template",
                side_effect=RuntimeError("boom"),
            ),
        ):
            result = await BookPageListsPartial.generate_async(workId="/works/OL1W", editionId="", user=None)

        assert result["hasLists"] is True
        assert result["partials"] == [BookPageListsPartial.RENDER_FALLBACK]


def _stores(bwb=None, amz=None, title="A Title", isbn="9780190906764", asin="0190906766", author=None) -> dict:
    ctx = AffiliateStoreBuildContext(title, isbn, asin, bwb, amz, author)
    return {store.key: store for store in build_stores(ctx)}


class TestBuildStores:
    def test_bwb_new_and_used(self):
        bwb = betterworldbooks_fmt("9780190906764", new_price="9.99", new_qty=3, used_price="4.28", used_qty=12) | {"market_price": "$12.49"}
        stores = _stores(bwb=bwb)
        assert stores["betterworldbooks"].offers == (
            AffiliateOffer(price="$9.99", amount=9.99, condition="new", quantity=3),
            AffiliateOffer(price="$4.28", amount=4.28, condition="used", quantity=12),
        )
        assert stores["betterworldbooks"].lowest_offer.price == "$4.28"
        assert stores["amazon"].offers == (AffiliateOffer(price="$12.49", amount=12.49),)

    def test_bwb_skips_condition_with_no_copies(self):
        bwb = betterworldbooks_fmt("9780190906764", new_price="9.99", new_qty=0, used_price="4.28", used_qty=1)
        assert [offer.condition for offer in _stores(bwb=bwb)["betterworldbooks"].offers] == ["used"]

    def test_bwb_legacy_metadata_falls_back_to_single_price(self):
        bwb = betterworldbooks_fmt("9780190906764", qlt="used", price="5.99") | {"new_price": None, "used_price": None}
        assert _stores(bwb=bwb)["betterworldbooks"].offers == (AffiliateOffer(price="$5.99", amount=5.99, condition="used"),)

    def test_out_of_stock_needs_explicit_zero_counts(self):
        assert _stores(bwb=betterworldbooks_fmt("9780190906764", new_qty=0, used_qty=0))["betterworldbooks"].out_of_stock
        assert not _stores(bwb=betterworldbooks_fmt("9780190906764"))["betterworldbooks"].out_of_stock
        assert not _stores()["betterworldbooks"].out_of_stock

    def test_amazon_offer_details(self):
        amz = {
            "price": "$6.12",
            "price_amt": 612,
            "list_price": "$17.00",
            "price_savings_pct": 64.4,
            "condition": "Used",
            "sub_condition": "LikeNew",
            "availability_message": "Usually ships within 2 to 3 days",
            "merchant": "Amazon.com",
            "deal_badge": "Limited time deal",
        }
        amazon = _stores(amz=amz)["amazon"]
        assert amazon.offers == (AffiliateOffer(price="$6.12", amount=6.12, condition="used", sub_condition="like_new", list_price="$17.00", savings_pct=64),)
        assert (amazon.availability, amazon.seller, amazon.deal) == ("Usually ships within 2 to 3 days", "Amazon.com", "Limited time deal")

    def test_no_metadata_has_no_offers(self):
        assert all(not store.offers for store in _stores().values())


class TestStoreLinks:
    def test_isbn_links_to_each_store_product_page(self):
        stores = _stores()
        assert stores["betterworldbooks"].link == "https://www.betterworldbooks.com/product/detail/9780190906764"
        assert "/dp/0190906766/" in stores["amazon"].link
        assert stores["bookshop-org"].link.endswith("/9780190906764")

    def test_no_isbn_searches_every_store_by_title_and_author(self):
        stores = _stores(isbn=None, asin=None, author="An Author")
        assert list(stores) == ["betterworldbooks", "amazon", "bookshop-org"]
        assert stores["betterworldbooks"].link.endswith("/search/results?q=A+Title+An+Author")
        assert "/s?k=A%20Title%20An%20Author&i=stripbooks" in stores["amazon"].link
        assert stores["bookshop-org"].link.startswith("https://bookshop.org/beta-search?keywords=A+Title+An+Author")

    def test_searches_by_title_alone_when_the_author_is_unknown(self):
        assert _stores(isbn=None, asin=None)["betterworldbooks"].link.endswith("?q=A+Title")

    def test_nothing_to_search_by_leaves_only_the_bwb_row(self):
        assert list(_stores(title="", isbn=None, asin=None)) == ["betterworldbooks"]


def test_the_fulltext_band_renders_each_hits_quotes_as_html(request_context_fixture):
    request_context_fixture(lang="en")
    macro.load_macros("openlibrary", lazy=True)
    with_edition = FulltextRow(ocaid="a", snippets=[Snippet([("the ", False), ("whale", True)])], edition=web.storage(key="/books/OL1M", title="A"))
    hits = build_fulltext_hits([with_edition, FulltextRow(ocaid="b", snippets=[Snippet([("whale", True)])], title="No OL record")], user=None, cta=False)

    html = render_jinja_template("FulltextSearchSuggestion.html.jinja", hits=hits, phrase='"whale"', num_found="2", total=2, see_all_url="/search/inside?q=whale")

    soup = BeautifulSoup(html, "html.parser")
    assert [li.get("class") for li in soup.select("ul.list-books > li")] == [["searchResultItem", "sri--w-main"]] * 2
    assert [a.get_text() for a in soup.select("a.fsi-quote")] == ["…the whale…", "…whale…"]
    assert [s.get_text() for s in soup.select("a.fsi-quote strong")] == ["whale", "whale"]
    assert "&lt;" not in html
