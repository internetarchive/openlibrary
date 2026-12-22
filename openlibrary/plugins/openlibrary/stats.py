"""Hooks for collecting performance stats."""

import logging

import web

from infogami.utils import stats

logger = logging.getLogger("openlibrary.stats")


def stats_hook():
    """web.py unload hook to add X-OL-Stats header."""
    stats_summary = stats.stats_summary()
    try:
        web.header("X-OL-Stats", format_stats(stats_summary))
    except Exception as e:
        # don't let errors in stats collection break the app.
        print(str(e), file=web.debug)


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
