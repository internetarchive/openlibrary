"""
Script to read out data from thingdb and put it in couch so that it
can be queried by the /admin pages on openlibrary
"""

import datetime as dt
import logging

import web

from openlibrary.admin import numbers
from openlibrary.admin.vitals import gather_participation_scores, record_participation
from openlibrary.setup import setup_for_script
from openlibrary.utils.job_metrics import JobMetrics
from openlibrary.utils.request_context import site

logger = logging.getLogger(__name__)

COVERSTORE_DATABASE = "coverstore"


web.config.debug = False


class InvalidType(TypeError):
    pass


def connect_to_pg(database=None):
    """Connects to Infobase's database, or to `database` on the same server with the same
    credentials. Call it after `setup_for_script`, which loads `OL_DB_*` and infobase.yml."""
    params = dict(web.config.db_parameters)
    if database:
        params["db"] = database
    logger.debug(" Postgres Database : %s", params["db"])
    return web.database(**params)  # noqa: TID251


def store_data(data, date):
    uid = "counts-%s" % date
    logger.debug(" Updating stats for %s - %s", uid, data)
    doc = site.get().store.get(uid) or {}
    doc.update(data)
    doc["type"] = "admin-stats"
    # as per https://github.com/internetarchive/infogami/blob/master/infogami/infobase/_dbstore/store.py#L79-L83
    # avoid document collisions if multiple tasks updating stats in competition (race)
    doc["_rev"] = None
    site.get().store[uid] = doc


def run_gathering_functions(infobase_db, coverstore_db, start, end, prefix, key_prefix=None):
    """Runs all the data gathering functions with the given prefix
    inside the numbers module"""
    funcs = [x for x in dir(numbers) if x.startswith(prefix)]
    d = {}
    for i in funcs:
        fn = getattr(numbers, i)
        key = i.replace(prefix, "")
        if key_prefix:
            key = f"{key_prefix}_{key}"
        try:
            ret = fn(
                thingdb=infobase_db,
                coverdb=coverstore_db,
                start=start,
                end=end,
            )
            logger.info("  %s - %s", i, ret)
            d[key] = ret
        except numbers.NoStats:
            logger.warning("  %s - No statistics available", i)
        except Exception as k:
            logger.warning("  Failed with %s", k)
    return d


def setup_ol_config(openlibrary_config_file):
    """Setup OL configuration.

    Required for storing counts in store.
    """
    setup_for_script(openlibrary_config_file)


def main(openlibrary_config, ndays=1):
    cronjob = "store-counts-hourly" if int(ndays) == 1 else "store-counts-daily"
    with JobMetrics(cronjob) as metrics:
        store_counts(openlibrary_config, ndays, metrics)
    return 0


def store_counts(openlibrary_config, ndays, metrics: JobMetrics):
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(levelname)-8s : %(filename)-12s:%(lineno)4d : %(message)s",
    )
    # eventer's debug calls pass arguments without placeholders, which logging reports as a "Logging error" traceback.
    logging.getLogger("eventer").setLevel(logging.INFO)
    logger.info("Parsing config file")
    setup_ol_config(openlibrary_config)
    infobase_db = connect_to_pg()
    coverstore_db = connect_to_pg(COVERSTORE_DATABASE)

    # Gather delta and total counts
    # Total counts are simply computed and updated for the current day
    # Delta counts are computed by subtracting the current total from yesterday's total
    today = dt.datetime.now()
    yesterday = today - dt.timedelta(days=1)
    data = {}

    logger.info("Gathering total data")
    data.update(
        run_gathering_functions(
            infobase_db,
            coverstore_db,
            yesterday,
            today,
            prefix="admin_total__",
            key_prefix="total",
        )
    )

    store_data(data, today.strftime("%Y-%m-%d"))
    stored = len(data)
    # Now gather data which can be queried based on date ranges
    # The queries will be from the beginning of today till right now
    # The data will be stored as the counts of the current day.
    end = dt.datetime.now()  # - datetime.timedelta(days = 10)# Right now
    start = dt.datetime(hour=0, minute=0, second=0, day=end.day, month=end.month, year=end.year)  # Beginning of the day
    logger.info("Gathering range data")
    for i in range(int(ndays)):
        logger.info(" %s to %s", start, end)
        # Fresh per day: a key that raises NoStats or fails for this day mustn't inherit the later day's value.
        data = run_gathering_functions(infobase_db, coverstore_db, start, end, prefix="admin_range__")
        store_data(data, start.strftime("%Y-%m-%d"))
        stored += len(data)
        end = start
        start = end - dt.timedelta(days=1)

    # Gather participation scores for the previous hour
    if int(ndays) == 1:
        record_participation(gather_participation_scores(), metrics)

    metrics.inc("stats", stored)
    metrics.summary(days=ndays)
