import json
import time
from datetime import datetime

import httpx

from scripts.monitoring.utils import GraphiteEvent, bash_run


async def get_solr_updater_events(solr_next=False) -> list[GraphiteEvent]:
    """The updater's lag and, with the transactions source, its position and the newest transaction id."""
    service = "solr-updater"
    offset_file = "solr-update.offset"
    prefix = "stats.ol.solr"

    if solr_next:
        service = "solr-next-updater"
        offset_file = "solr-next-update.offset"
        prefix = "stats.ol.solr_next"

    # The updater keeps the Infobase log source's offset in offset_file and the transactions
    # source's in a JSON file next to it; the one written last belongs to the source running now.
    transactions_offset_file = offset_file.removesuffix(".offset") + ".transactions-offset.json"
    solr_offset = bash_run(
        f"docker exec openlibrary-{service}-1 sh -c 'cd /solr-updater-data && cat \"$(ls -t {offset_file} {transactions_offset_file} 2>/dev/null | head -n 1)\"'",
        capture_output=True,
    ).stdout.strip()

    now = int(time.time())
    events = []
    if solr_offset.startswith("{"):
        offset = json.loads(solr_offset)
        indexed_through = offset.get("indexed_through")
        if not indexed_through:
            raise ValueError(f"{service}'s {transactions_offset_file} has no indexed_through")
        last_processed_timestamp = int(datetime.fromisoformat(indexed_through).timestamp())
        if (latest_transaction := offset.get("latest_transaction")) is not None:
            events.append(GraphiteEvent(path=f"{prefix}.solr_updater_transaction", value=offset["transaction"], timestamp=now))
            events.append(GraphiteEvent(path=f"{prefix}.solr_updater_latest_transaction", value=latest_transaction, timestamp=now))
    else:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"http://localhost:7000/openlibrary.org/log/{solr_offset}?limit=1")
            data = response.json()
            last_processed_timestamp_str = data["data"][0]["timestamp"]

            # Parse ISO format timestamp
            dt = datetime.fromisoformat(last_processed_timestamp_str)
            last_processed_timestamp = int(dt.timestamp())

    lag_seconds = now - last_processed_timestamp
    return [GraphiteEvent(path=f"{prefix}.solr_updater_lag", value=lag_seconds, timestamp=now), *events]
