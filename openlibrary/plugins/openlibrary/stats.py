"""Hooks for collecting performance stats."""

import logging
import traceback
from typing import Any

import web

import openlibrary.plugins.openlibrary.filters as stats_filters
from infogami.utils import stats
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
    "infobase": "IB",
    "solr": "SR",
    "archive.org": "IA",
    "couchdb": "CD",
}


def process_stats(stats):
    """Process stats and returns a list of (label, count, time) for each entry."""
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
