"""Run every stage on the benchmark books and record what each one buys.

Usage: python -m bookocr.run [item ...]
"""

import json
import pickle
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

from bookocr import analysis, cluster, dataset, fetch, hocr, ia, questions, spacing, visual
from bookocr.edits import BookText, Edit, Judge, to_overrides
from bookocr.language import Lexicon

RESULTS = Path(__file__).resolve().parent.parent / "results"
VISUAL_WEIGHT, VISUAL_THRESHOLD = 1.5, 4.0
BUDGETS = (10, 25, 50)
"""Numbers of volunteer questions to evaluate."""


def _stage(judge: Judge, edits: list[Edit], leaves: list[int]) -> dict:
    s = judge.score(to_overrides(edits), leaves)
    return {"char_errors": s.char_errors, "chars": s.chars, "word_errors": s.word_errors, "words": s.words, "edits": len(edits)}


def run_book(entry: dict, log=print) -> dict:
    started = time.time()
    book = dataset.load_book(entry)
    log(f"{book.item} ({book.year}, {book.engine}): {len(book.pages)} pages")
    found = analysis.analyse(book, log=log)
    units, preds = found.units, found.preds
    lexicon = Lexicon(hocr.load_pages(ia.chocr_path(book.item)))
    text, judge = BookText(book), Judge(book)
    held_out = book.held_out

    stages = {"baseline": _stage(judge, [], held_out)}
    spaced = spacing.accept(spacing.candidates(book, lexicon))
    stages["spacing"] = _stage(judge, spaced, held_out)

    clusters = cluster.build(units)
    relabelled, suspects = cluster.decipher(clusters, units, text, lexicon, log=log)
    stages["clusters"] = _stage(judge, relabelled + spaced, held_out)

    seen = visual.candidates(units, preds, text, lexicon)
    accepted = visual.accept(seen, VISUAL_WEIGHT, VISUAL_THRESHOLD)
    automatic = relabelled + accepted + spaced
    stages["visual"] = _stage(judge, automatic, held_out)

    taken = {(leaf, i) for leaf, page in to_overrides(relabelled + accepted).items() for i in page}
    kept = {id(e) for e in accepted}
    asks = questions.build(units, preds, suspects, [e for e in seen if id(e) not in kept], taken)
    rng = np.random.default_rng(0)
    oracle = set(book.oracle)
    answered: list[questions.Question] = []
    human: list[Edit] = []
    skipped = 0
    for question in asks:
        if len(answered) >= max(BUDGETS):
            break
        if not questions.simulate(question, units, judge, oracle, rng):
            skipped += 1
            continue
        answered.append(question)
        human_now = questions.apply(question, units)
        human.extend(human_now)
        if len(answered) in BUDGETS:
            stages[f"human_{len(answered)}"] = _stage(judge, relabelled + accepted + human + spaced, held_out)
    for budget in BUDGETS:
        # Fewer answerable questions than the budget: the result is whatever all of them achieved.
        stages.setdefault(f"human_{budget}", _stage(judge, relabelled + accepted + human + spaced, held_out))
    outcome = Counter("mixed" if q.answer is None else "confirmed" if not questions.apply(q, units) else "relabelled" for q in answered)

    verdicts = {}
    for name, edits in (("spacing", spaced), ("clusters", relabelled), ("visual", accepted), ("human", human)):
        verdicts[name] = dict(judge.verdicts(edits, held_out))
    result = {
        "item": book.item,
        "year": book.year,
        "engine": book.engine,
        "pages": len(book.pages),
        "held_out_pages": len(held_out),
        "glyph_units": len(units.label),
        "stages": stages,
        "verdicts_on_held_out": verdicts,
        "questions": {"available": len(asks), "answered": len(answered), "unsimulable": skipped, **outcome},
        "seconds": round(time.time() - started),
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{book.item}.json").write_text(json.dumps(result, indent=2) + "\n")
    state = fetch.CACHE / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / f"{book.item}.pkl").write_bytes(pickle.dumps({"questions": asks[:80], "answered": answered, "automatic": automatic, "human": human}))
    errors = [stages[name]["char_errors"] for name in ("baseline", "visual", f"human_{max(BUDGETS)}")]
    log(f"  held-out character errors {errors[0]} -> {errors[1]} automatic -> {errors[2]} with questions ({result['seconds']}s)")
    return result


def main(items: list[str]) -> None:
    for entry in dataset.manifest():
        if items and entry["item"] not in items:
            continue
        try:
            run_book(entry)
        except Exception as error:  # noqa: BLE001
            print(f"{entry['item']} failed: {error!r}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
