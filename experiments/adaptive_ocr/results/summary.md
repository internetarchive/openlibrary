### Headline

| Measure | Archive OCR | Automatic stages | + 10 questions | + 50 questions | Tesseract 5 |
|---|---:|---:|---:|---:|---:|
| Character error rate, all books pooled | 1.14% | 0.84% | 0.80% | 0.78% | 1.27% |
| Character errors, median change per book (range) | | -19% (-45% to -10%) | -22% (-66% to -12%) | -22% (-66% to -12%) | |
| Word error rate, all books pooled | 4.34% | 2.59% | 2.46% | 2.42% | 4.32% |
| Word errors, median change per book (range) | | -31% (-64% to -6%) | -34% (-76% to -10%) | -34% (-76% to -10%) | |

### Character error rate on held-out pages (%)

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

### Word error rate on held-out pages (%)

| Book | Year | Tesseract 5 | Archive OCR | + spacing | + cluster relabels | + glyph model | + 10 questions | + 25 questions | + 50 questions | Change |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `discourseuponori00rous` | 1761 | 20.66 | 23.79 | 21.38 | 13.56 | 12.56 | 11.93 | 11.48 | 11.48 | -52% |
| `traditionsofpale00martrich` | 1830 | 2.96 | 3.91 | 1.79 | 1.79 | 1.40 | 0.92 | 0.92 | 0.92 | -76% |
| `narrativeofsojou1850gilb` | 1850 | 1.97 | 3.50 | 1.36 | 1.36 | 1.36 | 1.33 | 1.33 | 1.33 | -62% |
| `lifeofcharlotteb01gaskrich` | 1857 | 2.64 | 2.67 | 2.22 | 2.18 | 1.94 | 1.94 | 1.88 | 1.85 | -31% |
| `castawayonauckla01musg` | 1866 | 2.02 | 1.67 | 1.78 | 1.78 | 1.57 | 1.51 | 1.50 | 1.50 | -10% |
| `afterlondonorwil00jeff` | 1886 | 3.40 | 1.19 | 1.19 | 1.19 | 0.95 | 0.95 | 0.91 | 0.86 | -28% |
| `studyofbenjonson00swinrich` | 1889 | 5.38 | 6.05 | 4.67 | 4.67 | 4.50 | 4.19 | 4.19 | 4.19 | -31% |
| `travelsinwestafr00kingrich` | 1897 | 4.65 | 2.45 | 1.80 | 1.85 | 1.80 | 1.75 | 1.75 | 1.75 | -29% |
| `twixtlandseatale00conr` | 1912 | 2.10 | 1.59 | 0.83 | 0.83 | 0.86 | 0.86 | 0.86 | 0.86 | -46% |
| `returnofsoldier00west2` | 1918 | 4.10 | 6.95 | 4.69 | 4.69 | 4.53 | 4.38 | 4.38 | 4.38 | -37% |
| **All books pooled** | | | **4.34** | **3.32** | **2.80** | **2.59** | **2.46** | **2.42** | **2.42** | **-44%** |

### Edits judged against ground truth on held-out pages

| Book | Stage | Fixes | Neutral | Harms |
|---|---|---:|---:|---:|
| `discourseuponori00rous` | spacing | 138 | 53 | 12 |
| `discourseuponori00rous` | clusters | 865 | 13 | 7 |
| `discourseuponori00rous` | visual | 370 | 375 | 87 |
| `discourseuponori00rous` | human | 401 | 24 | 62 |
| `traditionsofpale00martrich` | spacing | 125 | 16 | 0 |
| `traditionsofpale00martrich` | visual | 56 | 27 | 5 |
| `traditionsofpale00martrich` | human | 37 | 0 | 0 |
| `narrativeofsojou1850gilb` | spacing | 160 | 26 | 1 |
| `narrativeofsojou1850gilb` | visual | 70 | 42 | 32 |
| `narrativeofsojou1850gilb` | human | 2 | 0 | 0 |
| `lifeofcharlotteb01gaskrich` | spacing | 37 | 9 | 0 |
| `lifeofcharlotteb01gaskrich` | clusters | 7 | 0 | 0 |
| `lifeofcharlotteb01gaskrich` | visual | 66 | 48 | 10 |
| `lifeofcharlotteb01gaskrich` | human | 17 | 1 | 0 |
| `castawayonauckla01musg` | spacing | 6 | 37 | 23 |
| `castawayonauckla01musg` | clusters | 0 | 5 | 0 |
| `castawayonauckla01musg` | visual | 118 | 26 | 29 |
| `castawayonauckla01musg` | human | 19 | 0 | 0 |
| `afterlondonorwil00jeff` | visual | 50 | 15 | 17 |
| `afterlondonorwil00jeff` | human | 8 | 0 | 0 |
| `studyofbenjonson00swinrich` | spacing | 61 | 21 | 4 |
| `studyofbenjonson00swinrich` | visual | 103 | 94 | 31 |
| `studyofbenjonson00swinrich` | human | 13 | 0 | 0 |
| `travelsinwestafr00kingrich` | spacing | 90 | 3 | 12 |
| `travelsinwestafr00kingrich` | clusters | 0 | 0 | 8 |
| `travelsinwestafr00kingrich` | visual | 49 | 55 | 39 |
| `travelsinwestafr00kingrich` | human | 15 | 0 | 0 |
| `twixtlandseatale00conr` | spacing | 63 | 27 | 1 |
| `twixtlandseatale00conr` | visual | 4 | 14 | 5 |
| `returnofsoldier00west2` | spacing | 120 | 11 | 10 |
| `returnofsoldier00west2` | visual | 49 | 17 | 12 |
| `returnofsoldier00west2` | human | 21 | 1 | 1 |

### Simulated volunteer questions

| Book | Available | Answered | Relabelled a group | Confirmed the OCR | Mixed | No ground truth to simulate |
|---|---:|---:|---:|---:|---:|---:|
| `discourseuponori00rous` | 349 | 50 | 18 | 11 | 21 | 10 |
| `traditionsofpale00martrich` | 48 | 24 | 6 | 18 | 0 | 24 |
| `narrativeofsojou1850gilb` | 108 | 50 | 5 | 44 | 1 | 15 |
| `lifeofcharlotteb01gaskrich` | 68 | 37 | 3 | 28 | 6 | 31 |
| `castawayonauckla01musg` | 59 | 32 | 4 | 24 | 4 | 27 |
| `afterlondonorwil00jeff` | 64 | 46 | 2 | 42 | 2 | 18 |
| `studyofbenjonson00swinrich` | 118 | 50 | 1 | 42 | 7 | 56 |
| `travelsinwestafr00kingrich` | 114 | 50 | 3 | 44 | 3 | 33 |
| `twixtlandseatale00conr` | 19 | 12 | 0 | 12 | 0 | 7 |
| `returnofsoldier00west2` | 38 | 25 | 3 | 22 | 0 | 13 |
