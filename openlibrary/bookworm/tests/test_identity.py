"""Tests for the content-addressed dedup identity (#14923).

The ``ia_id`` ``provider:local_id:sha`` is what lets dedup keep uniqueness while
still re-importing updates, so these pin the hash's two load-bearing properties:
stability (same record -> same id) and sensitivity (a changed record -> a new
id), plus the truncation shape and the field-order independence that keeps an
incidental key reorder from masquerading as an update. The record's own
``source_records`` is left clean -- only the ia_id carries the sha.
"""

import re

from openlibrary.bookworm.identity import (
    SHA_LENGTH,
    content_addressed_ia_id,
    content_sha,
)

RECORD = {
    "title": "A Beautiful Day",
    "authors": [{"name": "Nkuli Mabele"}],
    "languages": ["eng"],
    "publishers": ["Book Dash"],
    "source_records": ["bookdash:a-beautiful-day"],
    "identifiers": {"bookdash": ["a-beautiful-day"]},
}


def test_content_sha_is_truncated_lowercase_hex():
    sha = content_sha(RECORD)
    assert re.fullmatch(rf"[0-9a-f]{{{SHA_LENGTH}}}", sha), sha


def test_content_sha_is_stable_across_calls():
    assert content_sha(RECORD) == content_sha(RECORD)


def test_content_sha_is_independent_of_key_order():
    reordered = dict(reversed(list(RECORD.items())))
    assert list(reordered) != list(RECORD)
    assert content_sha(reordered) == content_sha(RECORD)


def test_content_sha_changes_when_a_field_changes():
    changed = {**RECORD, "title": "A Beautiful Day (Revised)"}
    assert content_sha(changed) != content_sha(RECORD)


def test_content_sha_changes_when_a_nested_value_changes():
    changed = {**RECORD, "authors": [{"name": "Someone Else"}]}
    assert content_sha(changed) != content_sha(RECORD)


def test_content_sha_ignores_source_records():
    """``source_records`` is the stable identity prefix; it must not feed the hash."""
    other_prefix = {**RECORD, "source_records": ["bookdash:some-other-slug"]}
    no_source = {key: value for key, value in RECORD.items() if key != "source_records"}
    assert content_sha(other_prefix) == content_sha(RECORD) == content_sha(no_source)


def test_ia_id_shape():
    ia_id = content_addressed_ia_id(RECORD)
    prefix, sha = ia_id.rsplit(":", 1)
    assert prefix == "bookdash:a-beautiful-day"
    assert sha == content_sha(RECORD)


def test_ia_id_keeps_the_clean_source_records_prefix():
    """The id is the record's own ``source_records`` id plus the sha -- nothing
    is stripped or rewritten in the prefix (Standard Ebooks ids carry slashes)."""
    se = {**RECORD, "source_records": ["standard_ebooks:jane-austen/pride-and-prejudice"]}
    ia_id = content_addressed_ia_id(se)
    assert ia_id.rsplit(":", 1)[0] == "standard_ebooks:jane-austen/pride-and-prejudice"


def test_ia_id_same_for_unchanged_record():
    assert content_addressed_ia_id(RECORD) == content_addressed_ia_id(RECORD)


def test_ia_id_differs_for_changed_record():
    changed = {**RECORD, "description": "new blurb"}
    assert content_addressed_ia_id(RECORD) != content_addressed_ia_id(changed)


def test_ia_id_differs_by_local_id_prefix():
    """Same content under two local ids stays two distinct identities."""
    one = {**RECORD, "source_records": ["bookdash:one"]}
    two = {**RECORD, "source_records": ["bookdash:two"]}
    assert content_addressed_ia_id(one) != content_addressed_ia_id(two)
