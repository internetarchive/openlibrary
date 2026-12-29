from types import SimpleNamespace

import httpx2
import pytest

from infogami import config
from openlibrary.core import fulltext
from openlibrary.utils import request_context


@pytest.mark.usefixtures("request_context_fixture")
class Test_fulltext_search_api:
    @pytest.mark.asyncio
    async def test_no_config(self):
        response = await fulltext.fulltext_search_api({})
        assert response == {"error": "Unable to prepare search engine"}

    @pytest.mark.asyncio
    async def test_query_exception(self, httpx_mock, monkeypatch):
        url = "http://mock"
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": url}, raising=False)
        request = httpx2.Request("GET", "http://mock")
        response = httpx2.Response(500, request=request)
        error = httpx2.HTTPStatusError("Unable to Connect", request=request, response=response)

        httpx_mock.add_exception(error)

        response = await fulltext.fulltext_search_api({"q": "hello"})
        assert response == {"error": "Unable to query search engine"}

    @pytest.mark.asyncio
    async def test_timeout(self, httpx_mock, monkeypatch):
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": "http://mock"}, raising=False)
        httpx_mock.add_exception(httpx2.ReadTimeout("timed out"))

        response = await fulltext.fulltext_search_api({"q": "hello"})
        assert response == {"error": "Unable to query search engine"}

    @pytest.mark.asyncio
    async def test_connection_error(self, httpx_mock, monkeypatch):
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": "http://mock"}, raising=False)
        httpx_mock.add_exception(httpx2.ConnectError("Connection refused"))

        response = await fulltext.fulltext_search_api({"q": "hello"})
        assert response == {"error": "Unable to query search engine"}

    @pytest.mark.asyncio
    async def test_bad_json(self, httpx_mock, monkeypatch):
        url = "http://mock"
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": url}, raising=False)
        httpx_mock.add_response(text="Not JSON")

        response = await fulltext.fulltext_search_api({"q": "hello"})
        assert response == {"error": "Error converting search engine data to JSON"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("page", "limit", "offset_kwarg", "expected_from"),
        [
            (1, 20, "NOT_PASSED", 0),  # offset not passed at all
            (1, 20, None, 0),  # offset=None explicitly
            (10, 20, "NOT_PASSED", 180),  # offset not passed, page 10
            (5, 20, 100, 100),  # explicit offset provided
        ],
    )
    async def test_pagination_offset_calculation(self, httpx_mock, monkeypatch, page, limit, offset_kwarg, expected_from):
        url = "http://mock"
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": url}, raising=False)
        httpx_mock.add_response(json={"hits": {"hits": []}})

        # Conditionally build kwargs to test "not passed" scenario
        kwargs = {"page": page, "limit": limit}
        if offset_kwarg != "NOT_PASSED":
            kwargs["offset"] = offset_kwarg

        await fulltext.fulltext_search_async("test", **kwargs)
        request = httpx_mock.get_request()
        assert f"from={expected_from}" in request.url.query.decode()

    @pytest.mark.asyncio
    async def test_duplicate_ocaids_all_hydrate(self, httpx_mock, monkeypatch):
        url = "http://mock"
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": url}, raising=False)
        httpx_mock.add_response(
            json={
                "hits": {
                    "total": 2,
                    "hits": [
                        {"fields": {"identifier": ["shared-ocaid"]}},
                        {"fields": {"identifier": ["shared-ocaid"]}},
                    ],
                }
            }
        )

        async def fake_availability(id_type, ocaids):
            return {"shared-ocaid": {"status": "open"}}

        monkeypatch.setattr(fulltext, "get_availability_async", fake_availability)

        edition = SimpleNamespace(ocaid="shared-ocaid", key="/books/OL1M")
        fake_site = SimpleNamespace(
            things=lambda q: ["/books/OL1M"],
            get_many=lambda keys: [edition],
        )
        monkeypatch.setattr(fulltext, "site", SimpleNamespace(get=lambda: fake_site))

        results = await fulltext.fulltext_search_async("test")
        hits = results["hits"]["hits"]
        assert [hit.get("edition") for hit in hits] == [edition, edition]
        assert [hit.get("availability") for hit in hits] == [{"status": "open"}, {"status": "open"}]


def test_the_editions_works_and_authors_load_in_one_batch_each(monkeypatch):
    work_author = SimpleNamespace(author=SimpleNamespace(key="/authors/OL1A"))
    work = SimpleNamespace(key="/works/OL1W", authors=[work_author])
    editions = [
        SimpleNamespace(key="/books/OL1M", works=[SimpleNamespace(key="/works/OL1W")], authors=[]),
        SimpleNamespace(key="/books/OL2M", works=[SimpleNamespace(key="/works/OL1W")], authors=[SimpleNamespace(key="/authors/OL2A")]),
        SimpleNamespace(key="/books/OL3M"),
    ]
    batches = []

    def get_many(keys):
        batches.append(keys)
        return [work] if keys == ["/works/OL1W"] else []

    monkeypatch.setattr(fulltext, "site", SimpleNamespace(get=lambda: SimpleNamespace(get_many=get_many)))

    fulltext.preload_works_and_authors(editions)

    assert batches == [["/works/OL1W"], ["/authors/OL1A", "/authors/OL2A"]]


class Test_phrase_query:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # The main case: no quotes at all.
            ("it was the best of times", '"it was the best of times"'),
            ("whale", '"whale"'),
            # Already a well-formed phrase: unchanged.
            ('"it was the best of times"', '"it was the best of times"'),
            ('"whale"', '"whale"'),
            # Curly quotes from a pasted passage, wrapping or inner.
            ("“it was the best of times”", '"it was the best of times"'),
            ("„it was the best of times‟", '"it was the best of times"'),
            ("he said “hello there” softly", 'he said "hello there" softly'),
            ('"United Nations" "world hunger"', '"United Nations" "world hunger"'),
            # A stray quote opening trailing text is closed; a trailing one is dropped.
            ('"it was the best of times', '"it was the best of times"'),
            ('"United Nations" "world hunger', '"United Nations" "world hunger"'),
            ('it was the best of times"', '"it was the best of times"'),
            ('hello there" softly', 'hello there" softly"'),
            ('12"record', '12"record"'),
            ('a""b', 'a""b'),
            # Field syntax outside typed quotes is broken up; inside them it is literal.
            ('title:"the sea"', 'title "the sea"'),
            ('Star Wars: "A New Hope: Part IV"', 'Star Wars "A New Hope: Part IV"'),
        ],
    )
    def test_wraps_in_straight_quotes(self, raw, expected):
        assert fulltext.phrase_query(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "it's a truth universally acknowledged",
            "‘single’ and ’curly’ apostrophes",  # noqa: RUF001 — the curly marks are the point
            "golum AND smeagol",
            "war OR peace NOT famine",
            "title: the sea",
            "well-known fact",
            "and/or the",
            "who are you?",
            "(see figure 3)",
            "best of tim*",
            "foo \\ bar",
            "façade naïve über 日本語",
        ],
    )
    def test_everything_but_double_quotes_is_literal(self, raw):
        assert fulltext.phrase_query(raw) == f'"{raw}"'

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("argentina brazil", True),
            ("  argentina\n brazil  ", True),
            ('"argentina brazil"', False),
            ("“argentina brazil”", False),
            ("argentina", False),
            ("", False),
            # The stray quote is dropped, so this is still auto-phrased.
            ('argentina brazil"', True),
            ('"argentina brazil', False),
        ],
    )
    def test_is_auto_phrased_query(self, raw, expected):
        assert fulltext.is_auto_phrased_query(raw) is expected

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("argentina brazil", "argentina brazil"),
            ("  argentina\n brazil  ", "argentina brazil"),
            ("“white whale”", '"white whale"'),
            ("languageSorter:English whale", "languageSorter English whale"),
            ("whale: harpoon", "whale harpoon"),
            ("golum AND smeagol", "golum AND smeagol"),
            ('  "  "  ', ""),
            ("   ", ""),
        ],
    )
    def test_all_words_query(self, raw, expected):
        assert fulltext.all_words_query(raw) == expected

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("  it was  the best ", '"it was the best"'),
            ("it was\nthe best\tof\r\ntimes", '"it was the best of times"'),
            ('" it was the best of times "', '" it was the best of times "'),
            ('  "it  was"   the best ', '"it was" the best'),
        ],
    )
    def test_collapses_whitespace(self, raw, expected):
        assert fulltext.phrase_query(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "   ", '"', '""', '"  "', "“”", " \n\t "])
    def test_nothing_to_search_is_empty(self, raw):
        assert fulltext.phrase_query(raw) == ""

    @pytest.mark.parametrize(
        "raw",
        [
            "it was the best of times",
            '"it was the best of times"',
            "“curly”",
            "  spaced   out  ",
        ],
    )
    def test_idempotent(self, raw):
        once = fulltext.phrase_query(raw)
        assert fulltext.phrase_query(once) == once


@pytest.mark.usefixtures("request_context_fixture")
class Test_is_passage_query:
    """Mirrors isPassageQuery() in search-modal/fulltext.js."""

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            # A quoted phrase — straight or curly — is an explicit passage signal.
            ('"the best of times"', True),
            ("say “hello there” softly", True),
            ('a "b" c', True),
            # 5+ words reads as remembered passage text.
            ("it was the best of times", True),
            # Short unquoted queries read as title/author lookups.
            ("happiness paradox", False),
            ("one two three four", False),
            ("whale", False),
            # Empty or unbalanced quotes are not a phrase.
            ('""', False),
            ('"unbalanced quote', False),
            ("", False),
            ("   ", False),
        ],
    )
    def test_is_passage_query(self, query, expected):
        assert fulltext.is_passage_query(query) == expected


class Test_fulltext_search_async_phrasing:
    @pytest.fixture(autouse=True)
    def _req_context(self):
        # fulltext_search_api reads req_context, which is unset outside a request.
        token = request_context.req_context.set(request_context.create_context_for_script())
        yield
        request_context.req_context.reset(token)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("raw", "sent"),
        [
            ("it was the best of times", '"it was the best of times"'),
            ('"it was the best of times"', '"it was the best of times"'),
            ('he said "hello there" softly', 'he said "hello there" softly'),
            ("“it was the best of times”", '"it was the best of times"'),
        ],
    )
    async def test_backend_receives_phrase(self, httpx_mock, monkeypatch, raw, sent):
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": "http://mock"}, raising=False)
        # A nonzero total, so no all-words retry.
        httpx_mock.add_response(json={"hits": {"hits": [], "total": 1}})

        await fulltext.fulltext_search_async(raw)

        request = httpx_mock.get_request()
        assert request.url.params["q"] == sent
        assert request.url.params["olonly"] == "true"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", ["", "   ", '""', "“”", None])
    async def test_empty_phrase_skips_backend(self, httpx_mock, monkeypatch, raw):
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": "http://mock"}, raising=False)

        results = await fulltext.fulltext_search_async(raw)

        assert results == {"hits": {"hits": [], "total": 0}}
        assert httpx_mock.get_request() is None
        assert fulltext.fulltext_page(results) == ([], 0)

    @pytest.mark.asyncio
    async def test_backend_receives_all_words_when_requested(self, httpx_mock, monkeypatch):
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": "http://mock"}, raising=False)
        httpx_mock.add_response(json={"hits": {"hits": [], "total": 0}})

        results = await fulltext.fulltext_search_async("languageSorter:English whale", phrase=False)

        assert httpx_mock.get_request().url.params["q"] == "languageSorter English whale"
        assert "all_words_fallback" not in results

    @pytest.mark.asyncio
    async def test_zero_hit_phrase_retries_all_words_on_the_same_page(self, httpx_mock, monkeypatch):
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": "http://mock"}, raising=False)
        httpx_mock.add_response(json={"hits": {"hits": [], "total": 0}})
        httpx_mock.add_response(json={"hits": {"hits": [], "total": 42}})

        results = await fulltext.fulltext_search_async("argentina brazil", page=3, limit=20)

        first, retry = httpx_mock.get_requests()
        assert first.url.params["q"] == '"argentina brazil"'
        assert retry.url.params["q"] == "argentina brazil"
        assert retry.url.params["from"] == first.url.params["from"] == "40"
        assert results["all_words_fallback"] is True
        assert results["hits"]["total"] == 42

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("raw", "kwargs"),
        [
            ("whale", {}),
            ('"argentina brazil"', {}),
            ("argentina brazil", {"phrase": False}),
        ],
    )
    async def test_no_retry_unless_auto_phrased(self, httpx_mock, monkeypatch, raw, kwargs):
        monkeypatch.setattr(config, "plugin_inside", {"search_endpoint": "http://mock"}, raising=False)
        httpx_mock.add_response(json={"hits": {"hits": [], "total": 0}})

        results = await fulltext.fulltext_search_async(raw, **kwargs)

        assert len(httpx_mock.get_requests()) == 1
        assert "all_words_fallback" not in results


def test_exclude_ocaids_drops_scans_already_on_the_page():
    rows = [fulltext.FulltextRow(ocaid, []) for ocaid in ("a", "b", "c")]
    assert [r.ocaid for r in fulltext.exclude_ocaids(rows, ["b", "missing"])] == ["a", "c"]
    assert fulltext.exclude_ocaids(rows, []) == rows
