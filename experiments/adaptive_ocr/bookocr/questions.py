"""Pick the few glyph groups a person should look at, and apply their answers book-wide.

A question shows cropped samples of one visual pattern and asks what it says.
One answer relabels every occurrence, so questions are ranked by how many
glyphs they cover and how doubtful the current reading is.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from bookocr.edits import Edit, Judge
from bookocr.textnorm import fold

if TYPE_CHECKING:
    from bookocr.cluster import Cluster
    from bookocr.glyphs import Units
    from bookocr.model import Predictions

SHOWN = 12
"""Samples a volunteer sees per question."""
AGREEMENT = 0.75
"""Share of the shown samples that must read the same for an answer other than 'mixed'."""


@dataclass
class Question:
    kind: str
    """'cluster' (look-alikes whose words are mostly non-words), 'rare' (a label the book barely uses)
    or 'disagreement' (the book's model reads them differently)."""
    label: str
    size: int
    members: list[int]
    suggestions: list[str]
    priority: float
    answer: str | None = None
    """What the volunteer said the glyphs are; None for 'mixed / unsure'."""


def _promise(mean_gain: float) -> float:
    """Weight in (0, 1] for how far the suggested reading would make the surrounding words more plausible."""
    return float(np.clip(0.5 + mean_gain / 2, 0.05, 1.0))


def build(units: Units, preds: Predictions, suspects: list[Cluster], leftover: list[Edit], taken: set[tuple[int, int]]) -> list[Question]:
    """Questions about glyphs the automatic stages left alone, most valuable first.

    :param leftover: visual candidates that were not accepted.
    :param taken: (leaf, char index) pairs already edited.
    """

    def free(u: int) -> bool:
        return all((int(units.leaf[u]), int(units.first[u]) + k) not in taken for k in range(int(units.size[u])))

    questions: list[Question] = []
    asked: set[int] = set()
    for cluster in suspects:
        members = [int(u) for u in cluster.members if free(u)]
        if cluster.relabel is None and len(members) >= 5:
            # Non-words alone don't implicate this glyph; a relabel that would mend some of them does.
            best_gain = cluster.tried[0][1] if cluster.tried else -1.0
            questions.append(Question("cluster", cluster.label, cluster.size, members, [r for r, _ in cluster.tried[:2]], len(members) * _promise(best_gain)))
            asked.update(members)

    rare: dict[str, list[int]] = defaultdict(list)
    for u in np.flatnonzero(~np.isfinite(preds.own) & (units.size == 1)):
        if free(u) and int(u) not in asked:
            rare[units.label[u]].append(int(u))
    for label, members in rare.items():
        if len(members) >= 3:
            votes = Counter(preds.classes[preds.top[u, 0]] for u in members)
            questions.append(Question("rare", label, 1, members, [v for v, _ in votes.most_common(2)], len(members) * 0.6))
            asked.update(members)

    unit_at = {(int(leaf), int(first), int(size)): u for u, (leaf, first, size) in enumerate(zip(units.leaf, units.first, units.size))}
    groups: dict[tuple[str, str, int], list[tuple[int, float, float]]] = defaultdict(list)
    for edit in leftover:
        u = unit_at[(edit.leaf, edit.first, edit.size)]
        if edit.margin > 0 and free(u) and u not in asked:
            groups[(edit.old, edit.new, edit.size)].append((u, edit.margin, edit.gain))
    for (old, new, size), group in groups.items():
        if len(group) >= 3:
            confidence = float(np.mean([1 / (1 + np.exp(-m)) for _, m, _ in group]))
            questions.append(
                Question("disagreement", old, size, [u for u, _, _ in group], [new], len(group) * confidence * _promise(float(np.mean([g for _, _, g in group]))))
            )
    return sorted(questions, key=lambda q: -q.priority)


def simulate(question: Question, units: Units, judge: Judge, oracle: set[int], rng: np.random.Generator) -> bool:
    """Answer as a volunteer would, from ground truth on pages set aside for that purpose.

    :return: False when too few of the group's glyphs fall on those pages to simulate an answer.
    """
    visible = [u for u in question.members if int(units.leaf[u]) in oracle]
    if len(visible) > SHOWN:
        visible = [visible[i] for i in rng.choice(len(visible), SHOWN, replace=False)]
    readings = [t for u in visible if (t := judge.truth(int(units.leaf[u]), int(units.first[u]), question.size)) is not None]
    if len(readings) < 3:
        return False
    reading, count = Counter(readings).most_common(1)[0]
    question.answer = reading if count / len(readings) >= AGREEMENT else None
    return True


def apply(question: Question, units: Units) -> list[Edit]:
    if question.answer is None or question.answer == fold(question.label):
        return []
    return [Edit(int(units.leaf[u]), int(units.first[u]), question.size, question.label, question.answer, "human") for u in question.members]
