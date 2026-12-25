"""Group look-alike glyphs within one OCR label, and relabel whole groups at once.

A book printed with long s has thousands of glyphs the engine calls `f` that
are a different shape from the real `f`. No single instance is convincing, but
a tight visual cluster whose words nearly all become real words under one
substitution is: that is the evidence this module looks for.
"""

from __future__ import annotations

import string
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np
from sklearn.cluster import MiniBatchKMeans
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression

from bookocr.edits import BookText, Edit, Overrides, to_overrides

if TYPE_CHECKING:
    from bookocr.glyphs import Units
    from bookocr.language import Lexicon

_LOWER = string.ascii_lowercase
_SINGLES = list(_LOWER)
_PAIRS = [a + b for a in _LOWER for b in _LOWER]
RULE_GAIN = 2.0
"""Word-level gain needed to apply an established relabel to a glyph outside the clusters that established it."""


@dataclass
class Cluster:
    label: str
    size: int
    """1 for single-character units, 2 for pairs."""
    members: np.ndarray
    """Indices into the book's unit table."""
    nonword_rate: float = 0.0
    relabel: str | None = None
    mean_gain: float = 0.0
    tried: list[tuple[str, float]] = field(default_factory=list)
    """Best few relabels considered, with their mean language gain."""


def build(units: Units, min_members: int = 8, per_cluster: int = 80, max_k: int = 24, seed: int = 0) -> list[Cluster]:
    """Visually coherent sub-groups of every OCR label that occurs often enough."""
    by_label: dict[tuple[str, int], list[int]] = defaultdict(list)
    for u, (label, size) in enumerate(zip(units.label, units.size)):
        by_label[(label, int(size))].append(u)
    clusters = []
    for (label, size), members in by_label.items():
        members = np.array(members)
        if len(members) < min_members:
            continue
        k = min(max_k, len(members) // per_cluster)
        if k < 2:
            clusters.append(Cluster(label, size, members))
            continue
        pixels = units.images[members].reshape(len(members), -1).astype(np.float32) / 255.0
        reduced = PCA(n_components=min(16, len(members) - 1), random_state=seed).fit_transform(pixels)
        assigned = MiniBatchKMeans(n_clusters=k, random_state=seed, n_init=3).fit_predict(reduced)
        clusters.extend(Cluster(label, size, members[assigned == c]) for c in range(k) if (assigned == c).sum() >= min_members)
    return clusters


def _words(cluster: Cluster, units: Units) -> dict[tuple[int, int], list[int]]:
    """Members grouped by the word they sit in, so a word's long s's change together."""
    grouped: dict[tuple[int, int], list[int]] = defaultdict(list)
    for u in cluster.members:
        grouped[(int(units.leaf[u]), int(units.word[u]))].append(int(u))
    return grouped


def _gains(cluster: Cluster, relabel: str | None, units: Units, text: BookText, lexicon: Lexicon, current: Overrides, sample: list | None = None) -> list[float]:
    gains = []
    for (leaf, _), members in sample if sample is not None else _words(cluster, units).items():
        page = current.get(leaf, {})
        first = int(units.first[members[0]])
        before = text.word(leaf, first, page)
        if relabel is None:
            plausibility = lexicon.plausibility(before)
            gains.append(-1.0 if plausibility is None else plausibility)
            continue
        replace = dict(page)
        for u in members:
            start = int(units.first[u])
            replace[start] = relabel
            for extra in range(start + 1, start + cluster.size):
                replace[extra] = ""
        gains.append(lexicon.gain(before, text.word(leaf, first, replace)))
    return gains


def _suspects(clusters: list[Cluster], units: Units, text: BookText, lexicon: Lexicon, min_nonword: float) -> list[Cluster]:
    suspects = []
    for cluster in clusters:
        if not cluster.label.isalpha() or not cluster.label.islower():
            continue
        plaus = [p for p in _gains(cluster, None, units, text, lexicon, {}) if p >= 0]
        cluster.nonword_rate = float(np.mean([p == 0 for p in plaus])) if plaus else 0.0
        if cluster.nonword_rate >= min_nonword and len(plaus) >= 8:
            suspects.append(cluster)
    return suspects


def _propagate(
    label: str, relabel: str, seeds: set[int], taken: set[tuple[int, int]], units: Units, text: BookText, lexicon: Lexicon, current: Overrides
) -> list[Edit]:
    """Spread a relabel proven on pure clusters to the rest of that label's glyphs.

    Language picks training examples (words that only make sense one way); a
    classifier on the glyph images then decides the many words that make sense
    both ways, such as `fame` and `same`.
    """
    size = len(label)
    members = np.flatnonzero((units.label == label) & (units.size == size))
    if len(members) < 60:
        return []
    gains = np.zeros(len(members), np.float32)
    target = np.full(len(members), -1)
    for k, u in enumerate(members):
        leaf, first = int(units.leaf[u]), int(units.first[u])
        if int(u) in seeds:
            target[k] = 1
            continue
        if (leaf, first) in taken:
            continue
        page = current.get(leaf, {})
        replace = dict(page) | {first: relabel} | dict.fromkeys(range(first + 1, first + size), "")
        gains[k] = lexicon.gain(text.word(leaf, first, page), text.word(leaf, first, replace))
        if gains[k] >= RULE_GAIN:
            target[k] = 1
        elif gains[k] <= -RULE_GAIN:
            target[k] = 0
    if (target == 1).sum() < 20 or (target == 0).sum() < 20:
        return []
    pixels = units.images[members].reshape(len(members), -1).astype(np.float32) / 255.0
    features = PCA(n_components=32, random_state=0).fit_transform(pixels)
    known = target >= 0
    model = LogisticRegression(max_iter=1000, class_weight="balanced").fit(features[known], target[known])
    prob = model.predict_proba(features)[:, 1]
    edits = []
    for k, u in enumerate(members):
        leaf, first = int(units.leaf[u]), int(units.first[u])
        if int(u) in seeds or (leaf, first) in taken:
            continue
        if (prob[k] >= 0.9 and gains[k] >= -0.5) or (prob[k] >= 0.5 and gains[k] >= RULE_GAIN):
            edits.append(Edit(leaf, first, size, label, relabel, "cluster-model", margin=float(np.log(prob[k] / max(1e-6, 1 - prob[k]))), gain=float(gains[k])))
    return edits


def decipher(
    clusters: list[Cluster],
    units: Units,
    text: BookText,
    lexicon: Lexicon,
    *,
    min_nonword: float = 0.3,
    min_gain: float = 1.0,
    max_worse: float = 0.15,
    max_rounds: int = 40,
    log=print,
) -> tuple[list[Edit], list[Cluster]]:
    """Greedily accept the cluster relabel with the strongest language support, then look again.

    Later rounds see earlier relabels, so `poffefs` can become `possess` across two clusters.

    :return: the edits, and the suspicious clusters (resolved or not) for the question stage.
    """
    rng = np.random.default_rng(0)
    suspects = _suspects(clusters, units, text, lexicon, min_nonword)
    # Two-letter readings are limited to the letter pairs this book actually uses.
    pair_counts = Counter(label for label, size in zip(units.label, units.size) if size == 2 and label.isalpha() and label.islower())
    pairs = [label for label, _ in pair_counts.most_common(150)]
    word_keys = {id(c): set(_words(c, units)) for c in suspects}
    edits: list[Edit] = []
    propagated: set[tuple[str, str]] = set()
    for _ in range(3):
        cache: dict[int, tuple[float, str, list[float]] | None] = {}
        for _ in range(max_rounds):
            current = to_overrides(edits)
            best: tuple[float, Cluster, str, list[float]] | None = None
            for cluster in suspects:
                if cluster.relabel:
                    continue
                if id(cluster) not in cache:
                    words = list(_words(cluster, units).items())
                    sample = [words[i] for i in rng.choice(len(words), min(30, len(words)), replace=False)]
                    options = _SINGLES + (pairs if cluster.size == 2 or cluster.nonword_rate >= 0.5 else [])
                    rough = sorted(
                        ((float(np.mean(_gains(cluster, r, units, text, lexicon, current, sample))), r) for r in options if r != cluster.label), reverse=True
                    )[:3]
                    cluster.tried = [(r, g) for g, r in rough]
                    found = None
                    for estimate, relabel in rough:
                        if estimate < 0.5 * min_gain:
                            break
                        gains = _gains(cluster, relabel, units, text, lexicon, current)
                        mean, worse = float(np.mean(gains)), float(np.mean([g < -0.5 for g in gains]))
                        better = float(np.mean([g > 0.5 for g in gains]))
                        if mean >= min_gain and worse <= max_worse and better >= 0.5 and (found is None or mean * len(gains) > found[0]):
                            found = (mean * len(gains), relabel, gains)
                    cache[id(cluster)] = found
                if (found := cache[id(cluster)]) and (best is None or found[0] > best[0]):
                    best = (found[0], cluster, found[1], found[2])
            if best is None:
                break
            _, cluster, relabel, gains = best
            cluster.relabel, cluster.mean_gain = relabel, float(np.mean(gains))
            log(f"  cluster relabel {cluster.label!r} -> {relabel!r}: {len(cluster.members)} glyphs, mean gain {cluster.mean_gain:.2f}")
            for (_, members), gain in zip(_words(cluster, units).items(), gains):
                # Members whose word gets worse are left alone: clusters are never perfectly pure.
                if gain < 0:
                    continue
                edits.extend(Edit(int(units.leaf[u]), int(units.first[u]), cluster.size, cluster.label, relabel, "cluster", gain=gain) for u in members)
            # Pair edits go first so `fl` -> `st` isn't blocked by an earlier `f` -> `s` on the same glyph.
            edits.sort(key=lambda e: -e.size)
            # Only clusters sharing a word with the one just relabelled can have changed.
            touched = word_keys[id(cluster)]
            for other in suspects:
                if other is not cluster and id(other) in cache and not touched.isdisjoint(word_keys[id(other)]):
                    del cache[id(other)]

        rules = {(c.label, c.relabel) for c in suspects if c.relabel} - propagated
        if not rules:
            break
        for label, relabel in sorted(rules):
            seeds = {int(u) for c in suspects if c.label == label and c.relabel == relabel for u in c.members}
            taken = {(e.leaf, i) for e in edits for i in range(e.first, e.first + e.size)}
            spread = _propagate(label, relabel, seeds, taken, units, text, lexicon, to_overrides(edits))
            if spread:
                log(f"  spread {label!r} -> {relabel!r} to {len(spread)} more glyphs by image")
            edits.extend(spread)
            edits.sort(key=lambda e: -e.size)
        propagated |= rules
    return edits, suspects
