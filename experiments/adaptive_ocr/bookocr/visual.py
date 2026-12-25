"""Turn the glyph model's disagreements with the OCR into candidate edits."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from bookocr.edits import BookText, Edit
from bookocr.textnorm import fold

if TYPE_CHECKING:
    from bookocr.glyphs import Units
    from bookocr.language import Lexicon
    from bookocr.model import Predictions

MIN_MARGIN = -2.0
"""Candidates the model finds somewhat less likely than the OCR label are kept, so language evidence can tip them."""


def _is_junk(label: str) -> bool:
    return not any(ch.isalnum() for ch in label) and label.isascii()


def candidates(units: Units, preds: Predictions, text: BookText, lexicon: Lexicon) -> list[Edit]:
    found: list[Edit] = []
    classes = preds.classes
    known = np.isfinite(preds.own)
    # Symbol strings too rare to be a class (`'*`, `^'`) are usually one misread mark, so
    # the model's reading is taken against "anything else" instead of against the label.
    junk = np.array([not k and _is_junk(label) for k, label in zip(known, units.label)])
    interesting = np.flatnonzero((known & (preds.top_logp[:, 1] - preds.own > MIN_MARGIN)) | junk)
    for u in interesting:
        label, size = units.label[u], int(units.size[u])
        for k in range(preds.top.shape[1]):
            alt = classes[preds.top[u, k]]
            if junk[u]:
                p = min(float(np.exp(preds.top_logp[u, k])), 1 - 1e-6)
                margin = float(np.log(p / (1 - p)))
            else:
                margin = float(preds.top_logp[u, k] - preds.own[u])
            if margin <= MIN_MARGIN:
                break
            # A pair may only collapse into one character; pair-to-pair changes are
            # single substitutions the one-character units already cover.
            if alt == label or fold(alt) == fold(label) or (size == 2 and len(alt) != 1):
                continue
            edit = Edit(int(units.leaf[u]), int(units.first[u]), size, label, alt, "visual", margin)
            edit.gain = lexicon.gain(text.word(edit.leaf, edit.first), text.word_after(edit))
            found.append(edit)
            break
    return found


def accept(found: list[Edit], weight: float, threshold: float) -> list[Edit]:
    """Edits whose combined visual and language evidence clears the bar, strongest first."""
    scored = sorted(((e.margin + weight * e.gain, e) for e in found), key=lambda pair: -pair[0])
    return [e for s, e in scored if s >= threshold]
