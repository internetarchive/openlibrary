from bookocr.align import JOIN, page_text
from bookocr.edits import Edit, to_overrides
from bookocr.hocr import Char, Line, Page, Word


def _page(*lines: str) -> Page:
    page = Page(leaf=0, width=100, height=100)
    for text in lines:
        words = [Word([Char(c, 0, 0, 1, 1, 100.0) for c in w]) for w in text.split()]
        page.lines.append(Line(words, (0, 0, 1, 1)))
    return page


def test_earlier_edit_wins_on_shared_character():
    edits = [Edit(0, 0, 2, "cl", "d", "cluster"), Edit(0, 1, 1, "l", "t", "visual")]
    assert to_overrides(edits) == {0: {0: "d", 1: ""}}


def test_spacing_stacks_on_other_edits():
    page = _page("appearedm more")
    edits = [Edit(0, 7, 1, "d", "d ", "spacing"), Edit(0, 8, 1, "m", "in", "visual")]
    assert page_text(page, overrides=to_overrides(edits)[0]).text == "appeared in more"


def test_join_removes_an_invented_space():
    page = _page("rob ust men")
    edits = [Edit(0, 2, 1, "b", "b" + JOIN, "spacing")]
    assert page_text(page, overrides=to_overrides(edits)[0]).text == "robust men"
