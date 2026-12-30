import json
import time
from datetime import datetime

from scripts.monitoring.utils import GraphiteEvent, bash_run


async def get_solr_updater_events(solr_next=False) -> list[GraphiteEvent]:
    """The updater's lag, its position and the newest transaction id."""
    service = "solr-updater"
    offset_file = "solr-update.transactions-offset.json"
    prefix = "stats.ol.solr"

    if solr_next:
        service = "solr-next-updater"
        offset_file = "solr-next-update.offset"
        prefix = "stats.ol.solr_next"

    solr_offset = bash_run(
        f"docker exec openlibrary-{service}-1 cat /solr-updater-data/{offset_file}",
        capture_output=True,
    ).stdout.strip()

    # Not running, or not started yet: the file holds a start point written by hand.
    if not solr_offset.startswith("{"):
        return []

    now = int(time.time())
    offset = json.loads(solr_offset)
    indexed_through = offset.get("indexed_through")
    if not indexed_through:
        raise ValueError(f"{service}'s {offset_file} has no indexed_through")
    lag_seconds = now - int(datetime.fromisoformat(indexed_through).timestamp())
    events = [GraphiteEvent(path=f"{prefix}.solr_updater_lag", value=lag_seconds, timestamp=now)]
    if (latest_transaction := offset.get("latest_transaction")) is not None:
        events.append(GraphiteEvent(path=f"{prefix}.solr_updater_transaction", value=offset["transaction"], timestamp=now))
        events.append(GraphiteEvent(path=f"{prefix}.solr_updater_latest_transaction", value=latest_transaction, timestamp=now))
    return events
