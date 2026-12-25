from bookocr.align import page_text, score, truth_for
from bookocr.hocr import Char, Line, Page, Word
from bookocr.textnorm import normalize


def _page(*lines: str) -> Page:
    page = Page(leaf=0, width=100, height=100)
    for text in lines:
        words = [Word([Char(c, 0, 0, 1, 1, 100.0) for c in w]) for w in text.split()]
        page.lines.append(Line(words, (0, 0, 1, 1)))
    return page


def test_normalize_folds_typography_not_letters():
    assert normalize("“ ﬁne ” —  he said ;  ‘ no ’ and the boys' cat") == "\"fine\"—he said;'no'and the boys'cat"  # noqa: RUF001


def test_line_end_hyphen_rejoined_only_before_lowercase():
    assert page_text(_page("a con-", "tinued tale of Anglo-", "Saxon")).text == "a continued tale of Anglo- Saxon"


def test_overrides_split_merge_and_delete():
    page = _page("bom", "cify")
    assert page_text(page, overrides={2: "rn", 5: "t"}).text == "born city"
    assert page_text(page, overrides={0: ""}).text == "om cify"


def test_truth_maps_substitutions_and_splits():
    ocr = page_text(_page("He was bom in the cify"))
    truth = truth_for(ocr, "He was born in the city")
    chars = "Hewasbominthecify"
    m, f = chars.index("m"), chars.index("f")
    assert truth.of(m, m) == "rn"
    assert truth.of(f, f) == "t"
    assert truth.of(0, 1) == "He"


def test_truth_maps_merges():
    ocr = page_text(_page("a clog"))
    truth = truth_for(ocr, "a dog")
    assert truth.of(1, 2) == "d"
    assert truth.of(1, 1) is None


def test_score_counts_characters_and_words():
    s = score("the quick brovvn fox", "the quick brown fox")
    assert (s.char_errors, s.chars, s.word_errors, s.words) == (2, 19, 1, 4)


def test_truth_ignores_space_dragged_into_a_misread():
    ocr = page_text(_page("he said 5 and"))
    truth = truth_for(ocr, "he said; and")
    five = "hesaid5and".index("5")
    assert truth.of(five, five) == ";"
