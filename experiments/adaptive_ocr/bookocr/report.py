"""Collect per-book results into one Markdown table.

Usage: python -m bookocr.report
"""

import json

from bookocr.run import BUDGETS, RESULTS

STAGES = ["baseline", "spacing", "clusters", "visual", *[f"human_{b}" for b in BUDGETS]]
HEADINGS = ["Archive OCR", "+ spacing", "+ cluster relabels", "+ glyph model", *[f"+ {b} questions" for b in BUDGETS]]


def _rate(stage: dict, unit: str) -> float:
    return 100 * stage[f"{unit}_errors"] / max(1, stage[f"{unit}s"])


def _table(results: list[dict], unit: str, tesseract: dict[str, dict]) -> list[str]:
    lines = ["| Book | Year | Tesseract 5 | " + " | ".join(HEADINGS) + " | Change |", "|---|---|" + "---:|" * (len(HEADINGS) + 2)]
    totals = {name: [0, 0] for name in STAGES}
    for r in results:
        cells = [f"{_rate(r['stages'][name], unit):.2f}" for name in STAGES]
        first, last = r["stages"]["baseline"][f"{unit}_errors"], r["stages"][STAGES[-1]][f"{unit}_errors"]
        other = tesseract.get(r["item"])
        lines.append(
            f"| `{r['item']}` | {r['year']} | {_rate(other, unit):.2f} | " + " | ".join(cells) + f" | {100 * (last - first) / max(1, first):+.0f}% |"
            if other
            else f"| `{r['item']}` | {r['year']} | n/a | " + " | ".join(cells) + f" | {100 * (last - first) / max(1, first):+.0f}% |"
        )
        for name in STAGES:
            totals[name][0] += r["stages"][name][f"{unit}_errors"]
            totals[name][1] += r["stages"][name][f"{unit}s"]
    pooled = [f"{100 * e / max(1, n):.2f}" for e, n in totals.values()]
    first, last = totals["baseline"][0], totals[STAGES[-1]][0]
    lines.append("| **All books pooled** | | | " + " | ".join(f"**{c}**" for c in pooled) + f" | **{100 * (last - first) / max(1, first):+.0f}%** |")
    return lines


def _headline(results: list[dict], tesseract: dict[str, dict]) -> list[str]:
    lines = ["| Measure | Archive OCR | Automatic stages | + 10 questions | + 50 questions | Tesseract 5 |", "|---|---:|---:|---:|---:|---:|"]
    for unit, name in (("char", "Character"), ("word", "Word")):
        cells = []
        for stage in ("baseline", "visual", "human_10", f"human_{max(BUDGETS)}"):
            errors = sum(r["stages"][stage][f"{unit}_errors"] for r in results)
            total = sum(r["stages"][stage][f"{unit}s"] for r in results)
            cells.append(f"{100 * errors / max(1, total):.2f}%")
        other = [tesseract[r["item"]] for r in results if r["item"] in tesseract]
        cells.append(f"{100 * sum(o[f'{unit}_errors'] for o in other) / max(1, sum(o[f'{unit}s'] for o in other)):.2f}%" if other else "n/a")
        lines.append(f"| {name} error rate, all books pooled | " + " | ".join(cells) + " |")
        changes = []
        for stage in ("visual", "human_10", f"human_{max(BUDGETS)}"):
            per_book = sorted(100 * (r["stages"][stage][f"{unit}_errors"] / max(1, r["stages"]["baseline"][f"{unit}_errors"]) - 1) for r in results)
            middle = len(per_book) // 2
            median = per_book[middle] if len(per_book) % 2 else (per_book[middle - 1] + per_book[middle]) / 2
            changes.append(f"{median:+.0f}% ({per_book[0]:+.0f}% to {per_book[-1]:+.0f}%)")
        lines.append(f"| {name} errors, median change per book (range) | | " + " | ".join(changes) + " | |")
    return lines


def build() -> str:
    results = sorted((json.loads(p.read_text()) for p in RESULTS.glob("*.json") if not p.name.endswith(".tesseract.json")), key=lambda r: r["year"])
    tesseract = {r["item"]: r for p in RESULTS.glob("*.tesseract.json") for r in [json.loads(p.read_text())]}
    out = ["### Headline", "", *_headline(results, tesseract), ""]
    out += ["### Character error rate on held-out pages (%)", "", *_table(results, "char", tesseract), ""]
    out += ["### Word error rate on held-out pages (%)", "", *_table(results, "word", tesseract), ""]
    out += ["### Edits judged against ground truth on held-out pages", "", "| Book | Stage | Fixes | Neutral | Harms |", "|---|---|---:|---:|---:|"]
    for r in results:
        for stage, counts in r["verdicts_on_held_out"].items():
            if counts:
                out.append(f"| `{r['item']}` | {stage} | {counts.get('fix', 0)} | {counts.get('neutral', 0)} | {counts.get('harm', 0)} |")
    out += [
        "",
        "### Simulated volunteer questions",
        "",
        "| Book | Available | Answered | Relabelled a group | Confirmed the OCR | Mixed | No ground truth to simulate |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        q = r["questions"]
        cells = [q["available"], q["answered"], q.get("relabelled", 0), q.get("confirmed", 0), q.get("mixed", 0), q["unsimulable"]]
        out.append(f"| `{r['item']}` | " + " | ".join(map(str, cells)) + " |")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    text = build()
    (RESULTS / "summary.md").write_text(text)
    print(text)
