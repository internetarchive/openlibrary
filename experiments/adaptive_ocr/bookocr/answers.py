"""Apply a volunteer's answers, copied out of the prototype page, and score the result.

Usage: python -m bookocr.answers <item> <answers.json>
"""

import json
import pickle
import sys
from pathlib import Path

from bookocr import analysis, dataset, fetch, questions
from bookocr.edits import Judge, to_overrides


def main(item: str, path: str) -> None:
    entry = next(e for e in dataset.manifest() if e["item"] == item)
    book = dataset.load_book(entry)
    units = analysis.analyse(book).units
    state = pickle.loads((fetch.CACHE / "state" / f"{item}.pkl").read_bytes())
    asked: list[questions.Question] = state["questions"]
    human = []
    for given in json.loads(Path(path).read_text())["answers"]:
        question = asked[given["question"]]
        if question.label != given["label"]:
            raise SystemExit(f"question {given['question']} no longer matches this run; regenerate the prototype")
        question.answer = given["answer"]
        human.extend(questions.apply(question, units))
    judge = Judge(book)
    for name, edits in (("Archive OCR", []), ("automatic", state["automatic"]), ("automatic + these answers", state["automatic"] + human)):
        s = judge.score(to_overrides(edits), book.held_out)
        print(
            f"{name}: {s.char_errors} character errors ({100 * s.char_errors / s.chars:.2f}%), {s.word_errors} word errors on {len(book.held_out)} held-out pages"
        )
    print(f"{len(human)} glyphs relabelled by these answers: {dict(judge.verdicts(human, book.held_out))} on held-out pages")


if __name__ == "__main__":
    main(*sys.argv[1:3])
