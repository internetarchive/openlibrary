"""Shared pytest configuration for the bookworm feed tests.

Owns the opt-in gate for ``@pytest.mark.live`` tests: a live test makes a real
request to a feed's upstream (bookdash.org, standardebooks.org, ...), so it must
never run in normal local runs or in CI. It runs only when a human explicitly
sets ``RUN_LIVE_FEED_TESTS=1`` -- the single, intentional way to check that our
parsers still match the live site's shape.

This gate is shared across every non-OPDS feed's live test so the pattern stays
identical (one marker, one env flag, one skip mechanism). Per-feed live tests
just mark themselves ``@pytest.mark.live`` and consume this -- they do NOT
re-register the marker or re-implement the skip.
"""

import os

import pytest

RUN_LIVE_FEED_TESTS_ENV = "RUN_LIVE_FEED_TESTS"


def pytest_collection_modifyitems(config, items):
    """Skip every ``live``-marked test unless ``RUN_LIVE_FEED_TESTS=1``.

    Collection-time skip (not an autouse fixture) so the tests are always
    *collected* -- they show up as skipped with a clear reason, rather than
    silently vanishing -- but never make a network request unless opted in.
    """
    if os.environ.get(RUN_LIVE_FEED_TESTS_ENV) == "1":
        return
    skip_live = pytest.mark.skip(reason=f"live feed test: set {RUN_LIVE_FEED_TESTS_ENV}=1 to run (hits the real upstream)")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)
