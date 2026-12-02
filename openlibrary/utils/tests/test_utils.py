import pytest

from openlibrary.utils import (
    extract_numeric_id_from_olid,
    olid_to_key,
)


def test_extract_numeric_id_from_olid():
    assert extract_numeric_id_from_olid("/works/OL123W") == "123"
    assert extract_numeric_id_from_olid("OL123W") == "123"


@pytest.mark.parametrize("olid", ["OL123X", "ol123w", ""])
def test_olid_to_key_rejects_unknown_suffix(olid):
    with pytest.raises(ValueError, match="Invalid olid"):
        olid_to_key(olid)
