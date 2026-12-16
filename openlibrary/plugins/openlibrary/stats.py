"""Hooks for collecting performance stats."""

import logging
import os
import re
import sys
import traceback
from types import TracebackType
from typing import Any

import web

import openlibrary.plugins.openlibrary.filters as stats_filters
from infogami.utils import stats
from infogami.utils.app import find_mode, find_page, find_view
from openlibrary.core import stats as graphite_stats

logger = logging.getLogger("openlibrary.stats")

filters: dict[str, Any] = {}

# Page load times sent to Graphite, by metric name. "filter" names a function in filters.py that
# picks the requests to time; "time" is the stats_summary entry to send.
PAGELOAD_STATS: dict[str, dict[str, str]] = {
    "ol.pageload.all": {"filter": "all", "time": "total"},
    "ol.pageload.all.loggedin": {"filter": "loggedin", "time": "total"},
    "ol.pageload.all.not_loggedin": {"filter": "not_loggedin", "time": "total"},
    "ol.pageload.books": {"filter": "url", "pattern": r"/books/OL\d+M", "time": "total"},
    "ol.pageload.works": {"filter": "url", "pattern": r"/works/OL\d+W", "time": "total"},
    "ol.pageload.authors": {"filter": "url", "pattern": r"/authors/OL\d+A", "time": "total"},
    "ol.pageload.home": {"filter": "url", "pattern": "^/$", "time": "total"},
    "ol.pageload.recentchanges": {"filter": "url", "pattern": "/recentchanges.*", "time": "total"},
    "ol.pageload.lists": {"filter": "url", "pattern": "/lists", "time": "total"},
    "ol.pageload.readapi": {"filter": "url", "pattern": "/api/volumes/.*", "time": "total"},
    "ol.pageload.search": {"filter": "url", "pattern": "/search", "time": "total"},
    "ol.pageload.subjects": {"filter": "url", "pattern": "/subjects/.+", "time": "total"},
}


def evaluate_and_store_stat(name, stat, summary):
    """Evaluates whether the given statistic is to be recorded and if
    so, records it."""

    if not summary:
        return
    try:
        f = filters[stat["filter"]]
    except KeyError:
        logger.warning("Filter %s not registered", stat["filter"])
        return
    try:
        if f(**stat):
            if "time" in stat:
                graphite_stats.put(name, summary[stat["time"]]["time"] * 100)
            elif "count" in stat:
                # print "Storing count for key %s"%stat.count
                # XXX-Anand: where is the code to update counts?
                pass
            else:
                logger.warning("No storage item specified for stat %s", name)
    except Exception as k:
        logger.warning(f"Error while storing stats ({k}). Complete traceback follows")
        logger.warning(traceback.format_exc())


def update_all_stats(stats_summary):
    """
    Run through the filters and record requested items in graphite
    """
    for name, stat in PAGELOAD_STATS.items():
        evaluate_and_store_stat(name, stat, stats_summary)


def stats_hook():
    """web.py unload hook to add X-OL-Stats header.

    Also, send stats to graphite using statsd
    """
    stats_summary = stats.stats_summary()
    update_all_stats(stats_summary)
    try:
        web.header("X-OL-Stats", format_stats(stats_summary))
    except Exception as e:
        # don't let errors in stats collection break the app.
        print(str(e), file=web.debug)

    # This name is misleading. It gets incremented for more than just pages.
    # E.g. *.json requests (even ajax), image requests. Although I can't
    # see any *.js requests? So not sure exactly when we're called here.
    graphite_stats.increment("ol.pageviews")

    memcache_hits = 0
    memcache_misses = 0
    for s in web.ctx.get("stats", []):
        if s.name == "memcache.get":
            if s.data["hit"]:
                memcache_hits += 1
            else:
                memcache_misses += 1

    if memcache_hits:
        graphite_stats.increment("ol.memcache.hits", memcache_hits, rate=0.025)
    if memcache_misses:
        graphite_stats.increment("ol.memcache.misses", memcache_misses, rate=0.025)

    for name, value in stats_summary.items():
        name = name.replace(".", "_")
        time = value.get("time", 0.0) * 1000
        key = "ol." + name
        graphite_stats.put(key, time)


def format_stats(stats):
    s = " ".join("%s %d %0.03f" % entry for entry in process_stats(stats))
    return f'"{s}"'


labels = {
    "total": "TT",
    "memcache": "MC",
    "infobase": "IB",
    "solr": "SR",
    "archive.org": "IA",
    "couchdb": "CD",
}


def process_stats(stats):
    """Process stats and returns a list of (label, count, time) for each entry.

    Entries like "memcache.get" and "memcache.set" will be collapsed into "memcache".
    """
    d = {}
    for name, value in stats.items():
        name = name.split(".")[0]

        label = labels.get(name, "OT")
        count = value.get("count", 0)
        time = value.get("time", 0.0)

        xcount, xtime = d.get(label, [0, 0])
        d[label] = xcount + count, xtime + time

    return [(label, count, time) for label, (count, time) in sorted(d.items())]


def register_filter(name, function):

    filters[name] = function


def _encode_key_part(key_part: str) -> str:
    return key_part.replace(".", "_")


def _get_path_page_name() -> str:
    pageClass, _ = find_page()
    if pageClass is None:  # Check for view handlers
        pageClass, _ = find_view()
    if pageClass is None:  # Check for mode handlers
        pageClass, _ = find_mode()

    result = pageClass.__name__
    if hasattr(pageClass, "encoding") and not result.endswith(pageClass.encoding):
        result += "_" + pageClass.encoding

    return result


def _get_top_level_path_for_metric(full_path: str) -> str:
    """
    Normalize + shorten the string since it could be user-entered
    :param str full_path:
    """
    path_parts = full_path.strip("/").split("/")
    path = path_parts[0] or "home"
    return path.replace(".", "_")[:50]


def increment_error_count(key: str) -> None:
    """
    :param str key: e.g. ol.exceptions or el.internal-errors-segmented
    """
    top_url_path = "none"
    page_class = "none"
    if web.ctx and hasattr(web.ctx, "path") and web.ctx.path:
        top_url_path = _get_top_level_path_for_metric(web.ctx.path)
        page_class = _get_path_page_name()

    # Code that follows relies on these not being falsey, so alert ASAP if they are.
    exception_type, exception_value, tback = sys.exc_info()
    assert exception_type
    assert exception_value

    exception_type_name = exception_type.__name__
    # Log exception file
    top_path_in_tback = find_topmost_useful_file(exception_value, tback)
    path = os.path.split(top_path_in_tback)

    # log just filename, unless it's code.py (cause that's useless!)
    ol_file = path[1]
    if path[1] in ("code.py", "index.html", "edit.html", "view.html"):
        ol_file = os.path.split(path[0])[1] + "_" + _encode_key_part(path[1])

    metric_parts = [
        top_url_path,
        "class_" + page_class,
        ol_file,
        exception_type_name,
        "count",
    ]
    metric = ".".join([_encode_key_part(p) for p in metric_parts])
    graphite_stats.increment(key + "." + metric)


TEMPLATE_SYNTAX_ERROR_RE = re.compile(r"File '([^']+?)'")


def find_topmost_useful_file(exception: BaseException, tback: TracebackType | None) -> str:
    """
    Find the topmost path in the traceback stack that's useful to report.

    :param BaseException exception: error from e.g. sys.exc_inf()
    :param TracebackType tback: traceback from e.g. sys.exc_inf()
    :return: full path
    """
    file_path = "none"

    while tback is not None:
        cur_file = tback.tb_frame.f_code.co_filename
        if "/openlibrary" in cur_file:
            file_path = cur_file
        tback = tback.tb_next

    # Only some template errors name the failing template in their second argument
    args = exception.args
    if file_path.endswith("template.py") and len(args) > 1 and isinstance(args[1], str):
        m = TEMPLATE_SYNTAX_ERROR_RE.search(args[1])
        if m:
            file_path = m.group(1)

    return file_path


def setup():
    """
    This function is called from the main application startup
    routine to set things up.
    """

    # Initialise the stats filters
    register_filter("all", stats_filters.all)
    register_filter("url", stats_filters.url)
    register_filter("loggedin", stats_filters.loggedin)
    register_filter("not_loggedin", stats_filters.not_loggedin)
