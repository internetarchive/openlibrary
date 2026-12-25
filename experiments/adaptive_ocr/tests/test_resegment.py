from bookocr.resegment import Shape, _by_width, _one_to_one

WIDTHS = {"a": 10.0, "m": 16.0, "i": 4.0, "n": 10.0}


def _row(*spans: tuple[int, int]) -> list[Shape]:
    return [Shape(x0, 0, x1, 10) for x0, x1 in spans]


def test_one_shape_per_letter_counts_double_marks_twice():
    assert _one_to_one("an", _row((0, 10), (12, 22))) is not None
    assert _one_to_one('"a', _row((0, 3), (4, 7), (9, 19))) == [Shape(0, 0, 7, 10), Shape(9, 0, 19, 10)]
    assert _one_to_one("an", _row((0, 22))) is None


def test_touching_letters_are_split_by_expected_width():
    boxes = _by_width("main", _row((0, 26), (28, 32), (34, 44)), WIDTHS, 10.0)
    assert [(b.x0, b.x1) for b in boxes] == [(0, 16), (16, 26), (28, 32), (34, 44)]


def test_broken_letter_is_joined_and_stray_mark_passed_over():
    boxes = _by_width("man", _row((0, 7), (8, 16), (18, 28), (30, 40), (60, 62)), WIDTHS, 10.0)
    assert [(b.x0, b.x1) for b in boxes] == [(0, 16), (18, 28), (30, 40)]
