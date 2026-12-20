"""
Tests the stats gathering systems.
"""

import calendar
import datetime as dt
from functools import partial

import pytest
import web
import web.template

from openlibrary.core import admin
from openlibrary.core.admin import Stats

from .. import stats


class MockDoc(dict):
    def __init__(self, _id, *largs, **kargs):
        self.id = _id
        kargs["_key"] = _id
        super().__init__(*largs, **kargs)

    def __repr__(self):
        o = super().__repr__()
        return f"<{self.id} - {o}>"


def test_format_stats_entry():
    "Tests the stats performance entries"
    ps = stats.process_stats
    assert ps({"total": {"time": 0.1}}) == [("TT", 0, 0.1)]
    # assert ps({"total": {"time": 0.1346}}) == [("TT", 0, 0.135)]  # FIXME

    assert ps({"memcache": {"count": 2, "time": 0.1}}) == [("MC", 2, 0.100)]
    assert ps({"infobase": {"count": 2, "time": 0.1}}) == [("IB", 2, 0.100)]
    assert ps({"couchdb": {"count": 2, "time": 0.1}}) == [("CD", 2, 0.100)]
    assert ps({"solr": {"count": 2, "time": 0.1}}) == [("SR", 2, 0.100)]
    # assert ps({"archive.org": {"count": 2, "time": 0.1}}) == [("IA", 2, 0.100)]  # FIXME
    assert ps({"something-else": {"count": 2, "time": 0.1}}) == [("OT", 2, 0.100)]


def test_format_stats():
    "Tests whether the performance status are output properly in the the X-OL-Stats header"
    performance_stats = {"total": {"time": 0.2}, "infobase": {"count": 2, "time": 0.13}}
    assert stats.format_stats(performance_stats) == '"IB 2 0.130 TT 0 0.200"'


def test_stats_container():
    "Tests the Stats container used in the templates"
    # Test basic API and null total count
    ipdata = [{"foo": 1}] * 100
    s = Stats(ipdata, "foo", "nothing")
    expected_op = [(x, 1) for x in range(0, 140, 5)]
    assert list(s.get_counts()) == expected_op
    assert s.get_summary() == 28
    assert s.total == ""


def test_status_total():
    "Tests the total attribute of the stats container used in the templates"
    ipdata = [{"foo": 1, "total": x * 2} for x in range(1, 100)]
    s = Stats(ipdata, "foo", "total")
    assert s.total == 198
    # Test a total before the last
    ipdata = [{"foo": 1, "total": x * 2} for x in range(1, 100)]
    for i in range(90, 99):
        del ipdata[i]["total"]
        ipdata[90]["total"] = 2
    s = Stats(ipdata, "foo", "total")
    assert s.total == 2


def test_status_timerange():
    "Tests the stats container with a time X-axis"
    d = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    ipdata = []
    expected_op = []
    for i in range(10):
        doc = MockDoc(_id=d.strftime("counts-%Y-%m-%d"), foo=1)
        ipdata.append(doc)
        expected_op.append([calendar.timegm(d.timetuple()) * 1000, 1])
        d += dt.timedelta(days=1)
    s = Stats(ipdata, "foo", "nothing")
    assert s.get_counts(10, True) == expected_op[:10]


def test_rolling_counts_compare_with_four_weeks_earlier(monkeypatch):
    start = dt.date(2026, 10, 1)
    days = [start + dt.timedelta(days=i) for i in range(40)]
    # The stats script started writing `editors` on the fifth day.
    docs = [MockDoc(d.strftime("counts-%Y-%m-%d"), **({"editors": i} if i >= 4 else {})) for i, d in enumerate(days)]
    monkeypatch.setattr(admin, "get_count_docs", lambda ndays: docs)
    monkeypatch.setattr(web.ctx, "lang", "en", raising=False)

    counts = admin.get_rolling_counts(["editors", "unwritten"], ndays=90)

    assert counts["unwritten"] is None
    assert counts["editors"]["latest"] == 39
    assert counts["editors"]["earlier"] == 11
    assert len(counts["editors"]["chart"]["bars"]) == 36


def _error_from_template_py(func, error_type: type[Exception]) -> Exception:
    """Call `func` from a frame whose file looks like infogami's template.py, and return the `error_type` it raises."""
    code = compile("func()", "/openlibrary/infogami/utils/template.py", "exec")
    with pytest.raises(error_type) as excinfo:
        exec(code, {"func": func})
    return excinfo.value


def test_find_topmost_useful_file_single_argument_error():
    # Calling a template with the wrong arguments fails before its body runs
    template = web.template.Template("$def with (x)\n$x", filename="/openlibrary/openlibrary/templates/show.html")
    e = _error_from_template_py(partial(template, 1, 2), TypeError)
    assert len(e.args) == 1
    assert stats.find_topmost_useful_file(e, e.__traceback__).endswith("template.py")


def test_find_topmost_useful_file_template_syntax_error():
    path = "/openlibrary/openlibrary/templates/broken.html"
    e = _error_from_template_py(partial(web.template.Template, "$if x ==:\n    a\n", filename=path), SyntaxError)
    assert stats.find_topmost_useful_file(e, e.__traceback__) == path
