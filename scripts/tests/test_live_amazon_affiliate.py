"""Opt-in LIVE test: one real Amazon Creators API fetch through the affiliate server.

This is NOT run in CI. It makes real requests to Amazon's Creators API using the
production keys, so it only runs on a host that has them (the affiliate-server
container) AND when the operator opts in with ``RUN_LIVE_AMAZON_TESTS=1``.

    # On ol-home0, inside the affiliate-server container:
    RUN_LIVE_AMAZON_TESTS=1 \\
    OL_CONFIG=/olsystem/etc/openlibrary.yml \\
    pytest scripts/tests/test_live_amazon_affiliate.py -q -s

It proves the whole fetch-to-import-record path end to end against live data:
``load_config`` builds the Creators client, ``get_products`` returns metadata,
and that metadata maps to the exact import record the batch system expects -- a
content-addressed ``ia_id`` (``amazon:ASIN:sha``) and a price carried as an
``acquisitions`` entry. It stages NOTHING; it only asserts the record shape.

SECURITY -- this file never emits a secret. It prints only a safe summary: the
batch name, how many products were fetched, and per record the ia_id, title and
structured price. It never prints config values, keys, request headers or a raw
traceback.
"""

from __future__ import annotations

import os

import pytest
import requests
import web

from openlibrary.bookworm.identity import content_addressed_ia_id
from openlibrary.core.vendors import amazon_acquisition, clean_amazon_metadata_for_load
from scripts.affiliate_server import amazon_batch_name, load_config

# The real Session.request, captured at import time BEFORE openlibrary/conftest's
# autouse ``no_requests`` fixture monkeypatches it to raise. Restored for this one
# test so the Creators OAuth leg (which uses requests) can reach the network.
_REAL_SESSION_REQUEST = requests.sessions.Session.request

OL_CONFIG = os.environ.get("OL_CONFIG", "/olsystem/etc/openlibrary.yml")

# Sample ISBN-10 ASINs that should resolve on Amazon (the ones the module
# docstring suggests for manual testing).
SAMPLE_ASINS = ["195302114X", "0312368615"]

pytestmark = pytest.mark.skipif(
    not os.environ.get("RUN_LIVE_AMAZON_TESTS"),
    reason="opt-in live test; set RUN_LIVE_AMAZON_TESTS=1 (needs Creators keys, run on the affiliate-server container)",
)


@pytest.fixture
def allow_live_network(monkeypatch):
    """Restore real HTTP for this one test, defeating the autouse network block."""
    monkeypatch.setattr("requests.sessions.Session.request", _REAL_SESSION_REQUEST)


def test_live_amazon_fetch_builds_import_records(capsys, allow_live_network):
    load_config(OL_CONFIG)
    assert web.amazon_api is not None, f"amazon_creators_api is not configured in {OL_CONFIG}"

    products = web.amazon_api.get_products(SAMPLE_ASINS, serialize=True)
    assert products, "Creators API returned no products for the sample ASINs (check keys/proxy)"

    staged: list[tuple[str, dict]] = []
    for product in products:
        assert product.get("source_records"), "serialized product is missing source_records"
        record = clean_amazon_metadata_for_load(product)
        if acquisition := amazon_acquisition(product):
            record["acquisitions"] = [acquisition]
        ia_id = content_addressed_ia_id(record)
        # The batch system's dedup identity: amazon:ASIN:sha (two colons).
        assert ia_id.startswith("amazon:")
        assert ia_id.count(":") == 2
        staged.append((ia_id, record))

    priced = [record for _, record in staged if record.get("acquisitions")]
    assert priced, "no fetched product carried a price acquisition (Creators offers_v2 may be empty)"

    with capsys.disabled():
        print(f"\n[live] Amazon Creators API -> import records (batch {amazon_batch_name()}):")
        print(f"  fetched products : {len(products)}")
        print(f"  priced records   : {len(priced)}")
        for ia_id, record in staged:
            acquisition = (record.get("acquisitions") or [{}])[0]
            price = (acquisition.get("data") or {}).get("price")
            print(f"  {ia_id}  title={record.get('title')!r}  price={price}")
