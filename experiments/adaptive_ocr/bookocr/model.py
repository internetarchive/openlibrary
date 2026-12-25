"""A small classifier trained on one book's own glyphs, labelled by that book's existing OCR.

The OCR is mostly right, so its labels teach the typeface; where a model that
never saw a glyph confidently disagrees with the label, the label is suspect.
Cross-fitting (each page is predicted by a model trained on other pages)
keeps the network from simply memorising the errors it is meant to find.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import numpy as np
import torch
from torch import nn

from bookocr.glyphs import HEIGHT, WIDTH, Units

TOP_K = 5
EMBED = 128


class GlyphNet(nn.Module):
    def __init__(self, n_classes: int):
        super().__init__()

        def block(cin: int, cout: int) -> nn.Sequential:
            return nn.Sequential(nn.Conv2d(cin, cout, 3, padding=1), nn.BatchNorm2d(cout), nn.ReLU(inplace=True), nn.MaxPool2d(2))

        self.features = nn.Sequential(block(1, 16), block(16, 32), block(32, 64), nn.Flatten())
        self.embed = nn.Sequential(nn.Linear(64 * (HEIGHT // 8) * (WIDTH // 8), EMBED), nn.ReLU(inplace=True))
        self.head = nn.Sequential(nn.Dropout(0.2), nn.Linear(EMBED, n_classes))

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        embedding = self.embed(self.features(x))
        return self.head(embedding), embedding


@dataclass
class Predictions:
    classes: list[str]
    own: np.ndarray
    """Log-probability the model gives each unit's OCR label; -inf if the label is too rare to be a class."""
    top: np.ndarray
    """[N, TOP_K] class indices, most likely first."""
    top_logp: np.ndarray
    embedding: np.ndarray


def choose_classes(units: Units, min_single: int = 12, min_pair: int = 25) -> list[str]:
    counts = Counter(zip(units.label.tolist(), units.size.tolist()))
    return sorted(label for (label, size), n in counts.items() if n >= (min_single if size == 1 else min_pair))


def _train(images: np.ndarray, targets: np.ndarray, n_classes: int, epochs: int, cap: int, seed: int) -> GlyphNet:
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    net = GlyphNet(n_classes).to(memory_format=torch.channels_last)
    by_class = [np.flatnonzero(targets == c) for c in range(n_classes)]
    per_epoch = sum(min(len(ix), cap) for ix in by_class)
    batch = 256
    optimiser = torch.optim.AdamW(net.parameters(), lr=3e-3, weight_decay=1e-4)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimiser, max_lr=3e-3, total_steps=epochs * (per_epoch // batch + 1))
    loss_fn = nn.CrossEntropyLoss(label_smoothing=0.05)
    data, labels = torch.from_numpy(images), torch.from_numpy(targets)
    net.train()
    for _ in range(epochs):
        # Capping the commonest classes keeps an epoch short without starving rare glyphs.
        picked = np.concatenate([ix if len(ix) <= cap else rng.choice(ix, cap, replace=False) for ix in by_class if len(ix)])
        rng.shuffle(picked)
        for start in range(0, len(picked), batch):
            idx = torch.from_numpy(picked[start : start + batch])
            x = data[idx].float().div_(255).unsqueeze(1).contiguous(memory_format=torch.channels_last)
            x = torch.roll(x, (int(rng.integers(-1, 2)), int(rng.integers(-1, 2))), dims=(2, 3))
            logits, _ = net(x)
            loss = loss_fn(logits, labels[idx])
            optimiser.zero_grad(set_to_none=True)
            loss.backward()
            optimiser.step()
            schedule.step()
    return net


@torch.no_grad()
def _predict(net: GlyphNet, images: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    net.eval()
    logps, embeddings = [], []
    data = torch.from_numpy(images)
    for start in range(0, len(images), 2048):
        logits, embedding = net(data[start : start + 2048].float().div_(255).unsqueeze(1).contiguous(memory_format=torch.channels_last))
        logps.append(torch.log_softmax(logits, dim=1).numpy())
        embeddings.append(embedding.numpy().astype(np.float16))
    return np.concatenate(logps), np.concatenate(embeddings)


def cross_fit(units: Units, folds: int = 2, epochs: int = 4, cap: int = 1500, seed: int = 0, log=print) -> Predictions:
    classes = choose_classes(units)
    index = {label: i for i, label in enumerate(classes)}
    targets = np.array([index.get(label, -1) for label in units.label], np.int64)
    leaves = np.unique(units.leaf)
    fold_of_leaf = {int(leaf): i % folds for i, leaf in enumerate(leaves)}
    fold = np.array([fold_of_leaf[int(leaf)] for leaf in units.leaf])
    n = len(units.label)
    own = np.full(n, -np.inf, np.float32)
    top = np.zeros((n, TOP_K), np.int32)
    top_logp = np.zeros((n, TOP_K), np.float32)
    embedding = np.zeros((n, EMBED), np.float16)
    for held in range(folds):
        train = np.flatnonzero((fold != held) & (targets >= 0))
        test = np.flatnonzero(fold == held)
        net = _train(units.images[train], targets[train], len(classes), epochs, cap, seed + held)
        logp, emb = _predict(net, units.images[test])
        order = np.argsort(-logp, axis=1)[:, :TOP_K]
        top[test], top_logp[test], embedding[test] = order, np.take_along_axis(logp, order, axis=1), emb
        known = targets[test] >= 0
        own[test[known]] = logp[known, targets[test][known]]
        agree = float((order[known, 0] == targets[test][known]).mean())
        log(f"  fold {held}: trained on {len(train):,} units, agrees with OCR label on {agree:.2%} of {int(known.sum()):,}")
    return Predictions(classes, own, top, top_logp, embedding)
