"""Text normalisation shared by OCR output and ground truth before scoring.

Only typographic conventions that transcribers and engines legitimately
differ on are folded together; anything a reader would call a misreading stays.
"""

import unicodedata

_FOLD = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "`": "'",  # noqa: RUF001
        "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
        "–": "-", "‒": "-", "−": "-", "‐": "-", "‑": "-", "¬": "-",  # noqa: RUF001
        "―": "—",
        "⋅": ".", "·": ".",
        "\u00ad": None, "\u200b": None, "\u200c": None, "\u200d": None, "\ufeff": None,
    }
)  # fmt: skip
_NO_SPACE_BEFORE = set(",.;:!?)]")
_NO_SPACE_AFTER = set("([")
_TIGHT = set("\"'—")


def fold(text: str) -> str:
    """Character-level folding: ligatures, long s, quote and hyphen variants."""
    return unicodedata.normalize("NFKC", text).translate(_FOLD)


def squeeze(text: str) -> tuple[str, list[int]]:
    """Collapse whitespace and drop the spaces old typography put around punctuation and quotes.

    :return: the squeezed text, and for each of its characters the index it came from.
    """
    tokens: list[tuple[str, int]] = []
    for i, ch in enumerate(text):
        if ch.isspace():
            if tokens and tokens[-1][0] != " ":
                tokens.append((" ", -1))
        else:
            tokens.append((ch, i))
    if tokens and tokens[-1][0] == " ":
        tokens.pop()

    def at(k: int) -> str:
        return tokens[k][0] if 0 <= k < len(tokens) else " "

    out: list[str] = []
    origin: list[int] = []
    for k, (ch, i) in enumerate(tokens):
        if ch == " ":
            before, after = at(k - 1), at(k + 1)
            # A straight quote doesn't say whether it opens or closes, so spaces on
            # either side of one are dropped from OCR and ground truth alike.
            if after in _NO_SPACE_BEFORE or before in _NO_SPACE_AFTER or {before, after} & _TIGHT:
                continue
        out.append(ch)
        origin.append(i)
    return "".join(out), origin


def normalize(text: str) -> str:
    return squeeze(fold(text))[0]
