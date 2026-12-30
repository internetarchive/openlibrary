import pytest

from openlibrary.utils import (
    extract_numeric_id_from_olid,
    olid_to_key,
)


def test_extract_numeric_id_from_olid():
    assert extract_numeric_id_from_olid("/works/OL123W") == "123"
    assert extract_numeric_id_from_olid("OL123W") == "123"


@pytest.mark.parametrize("olid", ["OL123X", "fooW", "OLW", "OL12x3W", "/works/OL123W", ""])
def test_olid_to_key_rejects_invalid_olid(olid):
    with pytest.raises(ValueError, match="Invalid olid"):
        olid_to_key(olid)


@pytest.mark.parametrize(("olid", "key"), [("ol123w", "/works/OL123W"), (" OL123A ", "/authors/OL123A")])
def test_olid_to_key_normalizes_case_and_whitespace(olid, key):
    assert olid_to_key(olid) == key
