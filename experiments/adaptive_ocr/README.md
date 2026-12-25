# Book-adaptive OCR correction (experiment)

A research prototype, not part of the Open Library application. It asks one question:

> How much better can a scanned book's text get if we treat the book itself as training data, and add a few minutes of a volunteer's time?

It starts from the character-level OCR the Internet Archive already publishes for every scanned book (`*_chocr.html.gz`), so it needs no new OCR run. It is self-contained and can move to its own repository unchanged.

## What it does

For one book:

1. **Cut out every character.** Each OCR character box, and each adjacent pair of boxes, is cropped from the page image onto a canvas fixed to the line's baseline and x-height (`glyphs.py`). Pairs let the model weigh `rn` against `m` and `cl` against `d`.
2. **Fit a model of this book's typeface.** A small network is trained on the book's own glyphs, labelled by the book's own OCR (`model.py`). The OCR is mostly right, so the labels teach the type. Each page is predicted by a model that never saw it, so the network cannot memorise the errors it is meant to find.
3. **Repair word spacing.** Gaps between character boxes are compared with each line's own word gaps (`spacing.py`).
4. **Relabel look-alike groups.** Glyphs with the same OCR label are clustered by appearance. A cluster whose words nearly all become real words under one substitution is relabelled as a whole, then the relabel is spread to the rest of that label's glyphs by a classifier trained on the image (`cluster.py`). This is what recovers long s (`ſ` read as `f`).
5. **Correct single glyphs.** Where the book's model disagrees with the OCR, the change is accepted when visual evidence and word plausibility together clear a threshold (`visual.py`, `language.py`). A change that only language supports is never made.
6. **Ask a person the questions that matter most.** Whatever is still doubtful is grouped into questions of the form "these 95 marks were read as `fl`; what do they say?", ranked by how many glyphs one answer settles (`questions.py`). `prototype.py` builds a page that asks them.

## Benchmark

`benchmark/books.json` lists 10 public-domain books from 1761 to 1918. Ground truth is English Wikisource's validated transcription of the same scan, fetched page by page (`wikisource.py`), so edition differences are not counted as errors.

Each book uses up to 120 pages. Half are **oracle** pages: a simulated volunteer answers questions from the ground truth of glyphs on those pages only. The other half are **held out** and used only for scoring. The model, clusters and questions see all pages' images and OCR, but never the held-out ground truth.

Scoring folds typographic conventions that transcribers and engines legitimately differ on (curly quotes, spaces around punctuation, line-end hyphenation, ligatures, long s) and leaves out running heads and page numbers, which the transcription omits. See `textnorm.py` and `align.py`.

## Results

Scored on 564 held-out pages (794,555 characters of ground truth). Full tables, including word error rates and per-stage edit counts, are in [`results/summary.md`](results/summary.md).

| Measure | Archive OCR | Automatic stages | + 10 questions | + 50 questions | Tesseract 5 |
|---|---:|---:|---:|---:|---:|
| Character error rate, all books pooled | 1.14% | 0.84% | 0.80% | 0.78% | 1.27% |
| Character errors, median change per book (range) | | -19% (-45% to -10%) | -22% (-66% to -12%) | -22% (-66% to -12%) | |
| Word error rate, all books pooled | 4.34% | 2.59% | 2.46% | 2.42% | 4.32% |
| Word errors, median change per book (range) | | -31% (-64% to -6%) | -34% (-76% to -10%) | -34% (-76% to -10%) | |

Character error rate per book (%), each column adding one stage:

| Book | Year | Tesseract 5 | Archive OCR | + spacing | + cluster relabels | + glyph model | + 10 questions | + 25 questions | + 50 questions | Change |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `discourseuponori00rous` | 1761 | 5.50 | 7.12 | 6.90 | 5.34 | 4.74 | 4.41 | 4.27 | 4.24 | -41% |
| `traditionsofpale00martrich` | 1830 | 0.74 | 0.68 | 0.48 | 0.48 | 0.38 | 0.23 | 0.23 | 0.23 | -66% |
| `narrativeofsojou1850gilb` | 1850 | 0.44 | 0.51 | 0.32 | 0.32 | 0.28 | 0.28 | 0.28 | 0.28 | -46% |
| `lifeofcharlotteb01gaskrich` | 1857 | 0.80 | 0.66 | 0.62 | 0.60 | 0.54 | 0.54 | 0.52 | 0.52 | -22% |
| `castawayonauckla01musg` | 1866 | 0.47 | 0.44 | 0.46 | 0.46 | 0.38 | 0.35 | 0.35 | 0.35 | -21% |
| `afterlondonorwil00jeff` | 1886 | 1.15 | 0.38 | 0.38 | 0.38 | 0.34 | 0.34 | 0.33 | 0.32 | -17% |
| `studyofbenjonson00swinrich` | 1889 | 2.27 | 2.28 | 2.16 | 2.16 | 2.01 | 1.94 | 1.94 | 1.94 | -15% |
| `travelsinwestafr00kingrich` | 1897 | 1.46 | 0.61 | 0.55 | 0.56 | 0.55 | 0.54 | 0.54 | 0.54 | -12% |
| `twixtlandseatale00conr` | 1912 | 0.47 | 0.25 | 0.18 | 0.18 | 0.18 | 0.18 | 0.18 | 0.18 | -27% |
| `returnofsoldier00west2` | 1918 | 1.50 | 1.51 | 1.30 | 1.30 | 1.23 | 1.16 | 1.16 | 1.16 | -23% |
| **All books pooled** | | | **1.14** | **1.05** | **0.94** | **0.84** | **0.80** | **0.78** | **0.78** | **-31%** |

What the numbers say:

- **The automatic stages remove about a quarter of character errors and 40% of word errors overall.** The median book loses 19% of its character errors; the range is 10% to 45%.
- **Most of the word-level gain is spacing.** The older ABBYY output the Archive holds for eight of these books often drops the space between words, and the gap between character boxes recovers it. On the two books read with ABBYY 11 this stage does nothing or slight harm.
- **Cluster relabelling matters only for old typography, and there it matters a lot.** On the 1761 book it corrects 865 long-s misreadings on held-out pages against 7 harmful changes.
- **Single-glyph correction is the least precise stage:** 935 fixes against 267 harmful edits across all books. It would need a higher bar, or a person's confirmation, before its output could be published.
- **Simulated questions help two books and do little for the rest.** They take the 1830 book from 0.38% to 0.23% and the 1761 book from 4.74% to 4.24%; the other eight move by 0.03 points or less. Of 376 simulated answers, 45 changed the text, 287 confirmed the existing reading and 44 were "mixed". Ten questions capture nearly all of the benefit of fifty. Question selection, not the volunteer, is the weak point.
- **Answers applied to a whole group are not free of harm.** On the 1761 book, relabelling groups from answers made 401 fixes and 62 harmful changes on held-out pages, because a group of look-alikes is not always one character.
- **Current Tesseract is not better than the Archive's existing text on these books** (1.27% against 1.14% pooled). It is better on the 1761 and 1850 books, about level on five, and two to three times worse on `afterlondonorwil00jeff` and `travelsinwestafr00kingrich`.

The thresholds were set by hand while looking at `discourseuponori00rous`, `traditionsofpale00martrich` and `castawayonauckla01musg`, so those three are in-sample.

## Running it

```bash
cd experiments/adaptive_ocr
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python torch --index-url https://download.pytorch.org/whl/cpu
uv pip install --python .venv/bin/python -r requirements.txt

.venv/bin/python -m pytest                              # unit tests
.venv/bin/python -m bookocr.run                         # all books; or pass item identifiers
.venv/bin/python -m bookocr.tesseract                   # second-engine baseline (needs the tesseract binary)
.venv/bin/python -m bookocr.report                      # writes results/summary.md
.venv/bin/python -m bookocr.prototype discourseuponori00rous   # volunteer page, written under .cache/prototype/
.venv/bin/python -m bookocr.answers <item> answers.json # score answers copied out of that page
.venv/bin/python -m bookocr.proofread <item> 15,34,53   # page for proofreading those leaves by hand
```

Downloads and model output are cached under `.cache/` (set `BOOKOCR_CACHE` to move it). A first run fetches about 100 MB of page images per book. Wikisource rate-limits unauthenticated clients, so the first fetch of ground truth can take a few minutes per book; everything is cached after that. A book takes about five minutes on four CPU cores, most of it fitting the glyph model.

## Proofreading a book by hand

A book with no Wikisource transcription can still be scored. `proofread.py` builds a page that shows each scanned line above the OCR's reading of it, for a person to correct. The corrected lines, saved as `benchmark/truth/<item>.json`, are the ground truth for those leaves. The book's entry in `benchmark/books.json` names that file and says which leaves may be used for tuning (`tune`) and which are kept back for scoring (`held_out`). The glyph model is still fitted to the whole book.

`homoludensstudyo50huiz` (*Homo Ludens*, 1950, read by Tesseract 5) is set up this way with ten leaves. It stays out of the results until its truth file exists.

## Books read by Tesseract

The Archive has used Tesseract for new scans for some years. Its character boxes cannot be used as they come: they overlap, drift onto neighbouring letters or are evenly spaced guesses, and its word boxes often run on into the next word. `resegment.py` replaces them by matching each line's characters, in order, to the connected ink shapes on that line, splitting touching letters and joining broken ones by expected width. On *Homo Ludens* this raises the glyph model's agreement with the OCR text from 86% to 96%; the ABBYY-read benchmark books sit at 98-99% with the engine's own boxes.

## Limits and what is not built

- **The benchmark is small and English-only.** Ten books, one with long s. Thresholds were set by hand while looking at three of them (marked in the results), so those three are in-sample.
- **Ground truth descends from the same OCR.** Wikisource proofreaders start from the Archive's text and correct it. Errors that two proofreaders both missed count in the engine's favour, and a second engine is judged slightly harshly.
- **The volunteer is simulated.** No person has answered these questions yet, so the time per question is unmeasured. The simulation also cannot answer questions whose glyphs all fall on held-out pages.
- **No vision-language model baseline.** The question of how much adaptation adds over a strong modern model is still open; it needs an API key and a budget.
- **No language-model reviewer.** Word plausibility comes from word frequencies only, so errors that are real words (`he` for `be`) are caught only when the image evidence is strong.
- **Text the OCR missed entirely stays missing,** as do reading-order and layout errors. The pipeline can only relabel, split, merge or re-space characters the OCR found.
- **Not built:** rendering the recognised text back for comparison with the scan, cross-copy alignment, cross-book typeface learning, and writing corrected text back to the Archive.
