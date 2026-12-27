from typing import TYPE_CHECKING, Any

from openlibrary.core import db  # noqa: TID251
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.ratings import Ratings

if TYPE_CHECKING:
    from openlibrary.utils.job_metrics import JobMetrics


def record_participation(scores: dict[str, Any], metrics: JobMetrics) -> None:
    """Sets one `participation` value per score, labelled by kind (and shelf, for reading logs) and whether it counts distinct users."""
    for kind, total_key, distinct_key in (("star_ratings", "star_ratings", "distinct_star_ratings"), ("lists", "list_counts", "distinct_list_counts")):
        for distinct, key in (("false", total_key), ("true", distinct_key)):
            if (value := scores.get(key)) is not None:
                metrics.set("participation", value, kind=kind, distinct=distinct)
    for distinct, key in (("false", "reading_logs"), ("true", "distinct_reading_logs")):
        for shelf, value in scores.get(key, {}).items():
            metrics.set("participation", value, kind="reading_logs", shelf=shelf, distinct=distinct)


def gather_participation_scores() -> dict[str, int | dict[str, int]]:
    results: dict[str, int | dict[str, int]] = {}
    results.update(Ratings.calc_star_rating_counts_sync())
    results.update(Bookshelves.calc_reading_log_counts())
    results.update(calc_list_counts())
    return results


def calc_list_counts() -> dict[str, int]:
    results = {}
    oldb = db.get_db()
    total_lists_query = """
        select count(*) from thing where type = (select id from thing where key = '/type/list')
            AND created >= date_trunc('hour', now() - interval '1 hour')
            AND created <  date_trunc('hour', now());
    """
    totals = oldb.query(total_lists_query)
    results["list_counts"] = next(iter(totals))["count"]

    distinct_creators_query = """
        SELECT COUNT(DISTINCT split_part(key, '/', 3)) AS distinct_list_creators
        FROM thing
        WHERE type = (SELECT id FROM thing WHERE key = '/type/list')
            AND created >= date_trunc('hour', now() - interval '1 hour')
            AND created <  date_trunc('hour', now());
    """
    distinct_totals = oldb.query(distinct_creators_query)
    results["distinct_list_counts"] = next(iter(distinct_totals))["distinct_list_creators"]

    return results
