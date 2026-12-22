"""Tests for the numbers /stats/tasks renders server-side (openlibrary.views.loanstats)."""

import datetime as dt

import pytest

from openlibrary.contribute import initiatives
from openlibrary.core import admin
from openlibrary.fastapi import stats
from openlibrary.utils.request_context import RequestContextVars, req_context
from openlibrary.views import loanstats


@pytest.fixture
def request_lang():
    token = req_context.set(RequestContextVars(x_forwarded_for=None, user_agent=None, lang="en", solr_editions=False, print_disabled=False))
    yield
    req_context.reset(token)


def test_tasks_cards_show_dashes_until_the_counts_exist(request_lang):
    cards = loanstats.build_tasks_stats_cards({"tasks_saves_28d": {"latest": 1200, "earlier": 1000}}, [], None, dt.date(2026, 11, 30))
    assert [c["metric"] for c in cards] == ["saves", "tasks_editors", "saves_per_editor", "not_found"]
    assert cards[0]["value"] == "1,200"
    assert [c["value"] for c in cards[1:]] == ["—", "—", "—"]


def test_not_found_card_adds_both_doors_over_the_days_counted(request_lang):
    today = dt.date(2026, 11, 30)
    # The doors' counts began partway through the 28 days; the days before them don't blank the card.
    docs = [{"_key": "counts-2026-11-01"}, *day_docs(today, {"tasks_page_not_found_1d": 2, "book_page_not_found_1d": 1}, days=5)]
    cards = loanstats.build_tasks_stats_cards({"tasks_saves_28d": {"latest": 85}}, docs, None, today)
    not_found = cards[-1]
    assert not_found["value"] == "15"
    assert not_found["detail"] == "15.0% of answers"


def day_docs(today, values: dict[str, int], days: int = 28) -> list[dict]:
    return [{"_key": key, **values} for key in reversed(loanstats.day_keys(today, days))]


def test_editing_cards_lead_with_edits_and_count_new_editors(request_lang):
    today = dt.date(2026, 11, 9)
    counts = {
        "book_editors_28d": {"latest": 2500, "earlier": 2000},
        "new_book_editors_28d": {"latest": 2000},
        "tasks_saves_28d": {"latest": 280},
        "tasks_editors_28d": {"latest": 50},
    }
    docs = day_docs(today, {"book_edits": 100})
    by_metric = {c["metric"]: c for c in loanstats.build_editing_cards(counts, docs, today)}
    assert list(by_metric) == ["edits", "editors", "new_editors", "tasks_share"]
    assert by_metric["editors"]["split"] == {"returning": "500", "first_time": "2,000", "first_time_width": 80.0}
    assert by_metric["edits"]["value"] == "2,800"
    assert by_metric["new_editors"]["value"] == "2,000"
    assert by_metric["new_editors"]["detail"] == "80.0% of editors"
    assert by_metric["tasks_share"]["value"] == "10.0%"
    assert by_metric["tasks_share"]["detail"] == "of edits · 2.0% of editors"


def test_edits_need_every_day_of_the_window(request_lang):
    today = dt.date(2026, 11, 9)
    docs = day_docs(today, {"book_edits": 100}, days=27)
    by_metric = {c["metric"]: c for c in loanstats.build_editing_cards({}, docs, today)}
    assert by_metric["edits"]["value"] == "—"
    assert by_metric["tasks_share"]["value"] == "—"
    assert by_metric["tasks_share"]["detail"] == ""
    assert by_metric["new_editors"]["value"] == "—"


def test_guardrail_compares_tasks_with_the_same_fields_filled_elsewhere():
    counts = {
        "tasks_saves_undone_28d": {"latest": 6},
        "tasks_saves_28d": {"latest": 50},
        "other_fills_undone_28d": {"latest": 2},
        "other_fills_28d": {"latest": 40},
    }
    guardrail = loanstats.build_guardrail(counts)
    assert guardrail["tasks"]["all"] == {"undone": "6", "total": "50", "share": "12.0%"}
    assert guardrail["other"] == {"undone": "2", "total": "40", "share": "5.0%"}


def test_guardrail_splits_tasks_saves_by_door():
    counts = {
        "tasks_saves_undone_28d": {"latest": 6},
        "tasks_saves_28d": {"latest": 50},
        "book_page_saves_undone_28d": {"latest": 1},
        "book_page_saves_28d": {"latest": 20},
    }
    tasks = loanstats.build_guardrail(counts)["tasks"]
    assert tasks["tasks_page"] == {"undone": "5", "total": "30", "share": "16.7%"}
    assert tasks["book_page"] == {"undone": "1", "total": "20", "share": "5.0%"}
    # Before the book page counted its saves, every Tasks save was a Tasks page's.
    before = loanstats.build_guardrail({"tasks_saves_undone_28d": {"latest": 6}, "tasks_saves_28d": {"latest": 50}})["tasks"]
    assert before["tasks_page"] == before["all"]


def test_guardrail_hides_a_share_with_too_few_saves_behind_it():
    counts = {"tasks_saves_undone_28d": {"latest": 6}, "tasks_saves_28d": {"latest": 19}}
    guardrail = loanstats.build_guardrail(counts)
    assert guardrail["tasks"]["all"] == {"undone": "6", "total": "19", "share": None}
    assert guardrail["other"]["share"] is None


MOST_READ, TAGS = initiatives.MOST_READ, initiatives.TAGS


def test_initiative_counts_read_the_nested_snapshot_and_the_older_flat_keys():
    nested = {"initiatives": {TAGS.slug: {"open": 5}}, "initiative_slug": MOST_READ.slug, "initiative_open_gaps": 9}
    assert admin.initiative_counts(nested) == {TAGS.slug: {"open": 5}}
    flat = {"initiative_slug": MOST_READ.slug, "initiative_open_gaps": 9, "initiative_people": 4}
    assert admin.initiative_counts(flat) == {MOST_READ.slug: {"open": 9, "people": 4}}
    assert admin.initiative_counts({"saves": 3}) == {}


def test_every_started_initiative_gets_a_column(request_lang):
    started = [i for i in initiatives.BUILTIN if i.starts_at]
    projects = loanstats.build_initiatives([])
    assert [p["slug"] for p in projects] == [i.slug for i in started]
    assert all(p["percent"] == "—" and not p["complete"] for p in projects)
    # Each links to its project on /tasks; the headline one is /tasks itself.
    assert {p["url"] for p in projects if p["slug"] != initiatives.headline().slug} == {
        f"/tasks?initiative={i.slug}" for i in started if i.slug != initiatives.headline().slug
    }


def test_an_initiative_past_its_goal_is_complete(request_lang):
    docs = [{"initiatives": {MOST_READ.slug: {"percent": MOST_READ.goal}, TAGS.slug: {"percent": TAGS.goal - 1}}}]
    by_slug = {p["slug"]: p for p in loanstats.build_initiatives(docs)}
    assert by_slug[MOST_READ.slug]["complete"]
    assert not by_slug[TAGS.slug]["complete"]
    assert by_slug[MOST_READ.slug]["goal"] == f"Goal: {MOST_READ.goal}%"


def test_initiative_percent_counts_every_field_it_asks_about_on_every_book(request_lang):
    # 2 books x 4 fields = 8 slots, 3 open: 62%, rounded down
    docs = [{"initiative_slug": MOST_READ.slug, "initiative_open_gaps": 3, "initiative_editions": 2, "initiative_done_editions": 1}]
    most_read = loanstats.build_initiatives(docs)[0]
    assert len(MOST_READ.fields) == 4
    assert (most_read["percent"], most_read["done"], most_read["not_found"]) == ("62%", "1", "—")
    # Without a recorded start, the chart tops out at every slot
    assert most_read["start"] == 8


def test_each_initiative_reads_its_own_latest_snapshot(request_lang):
    docs = [
        {"initiatives": {TAGS.slug: {"open": 10, "editions": 5, "people": 1}}},
        {"initiatives": {MOST_READ.slug: {"open": 2, "editions": 2, "people": 1200}}},
    ]
    by_slug = {p["slug"]: p for p in loanstats.build_initiatives(docs)}
    assert by_slug[MOST_READ.slug]["open"] == "2"
    assert by_slug[MOST_READ.slug]["people"] == "<b>1,200</b> people have helped"
    # Today's doc has no genres snapshot yet, so yesterday's stands.
    assert by_slug[TAGS.slug]["open"] == "10"
    assert by_slug[TAGS.slug]["people"] == "<b>1</b> person has helped"


def test_series_has_a_line_per_initiative_aligned_to_the_days():
    days = [{}, {"initiative_slug": MOST_READ.slug, "initiative_open_gaps": 9}, {"initiatives": {MOST_READ.slug: {"open": 8}, TAGS.slug: {"open": 40}}}]
    assert stats.initiative_series(days) == {MOST_READ.slug: [None, 9, 8], TAGS.slug: [None, None, 40]}


def test_saves_by_field_add_up_across_days_most_first():
    docs = [
        {"tasks_saves_by_field_1d": {"publishers": 1, "number_of_pages": 2}},
        {},
        {"tasks_saves_by_field_1d": {"number_of_pages": 5, "mystery_field": 2}},
    ]
    rows = loanstats.build_saves_by_field(docs)
    assert [(r["label"], r["count"], r["share"], r["width"]) for r in rows] == [
        ("Page count", "7", "70%", 100),
        ("mystery_field", "2", "20%", 29),
        ("Publisher", "1", "10%", 14),
    ]
    assert loanstats.build_saves_by_field([]) == []


def test_saves_by_field_by_door():
    docs = [
        {"tasks_saves_by_field_1d": {"publishers": 4, "number_of_pages": 2}, "book_page_saves_by_field_1d": {"publishers": 1, "number_of_pages": 2}},
        {"tasks_saves_by_field_1d": {"covers": 3}},
    ]
    by_door = {door: [(r["label"], r["count"]) for r in loanstats.build_saves_by_field(docs, door)] for door in loanstats.DOORS}
    assert by_door["book_page"] == [("Page count", "2"), ("Publisher", "1")]
    # A Tasks page's are both doors' less the book page's; a field all saved on the book page drops out.
    assert by_door["tasks_page"] == [("Publisher", "3"), ("Cover", "3")]
    assert len(by_door["all"]) == 3
