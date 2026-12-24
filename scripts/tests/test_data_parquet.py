import sys
from unittest.mock import MagicMock

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.data_parquet import page_ranges, part_name


def test_page_ranges_cover_the_table_and_the_last_has_no_end():
    assert page_ranges(10, 4) == [(0, 4), (4, 8), (8, None)]
    assert page_ranges(8, 4) == [(0, 4), (4, None)]


def test_page_ranges_of_a_limited_table_all_have_ends():
    assert page_ranges(10, 4, open_ended=False) == [(0, 4), (4, 8), (8, 10)]


def test_page_ranges_of_an_empty_table_is_one_open_range():
    assert page_ranges(0, 4) == [(0, None)]


def test_part_names_sort_in_order():
    assert part_name("s3://b/p", 7) == "s3://b/p/part-00007.parquet"
