# v3 four-choice browser layout QA

**Reproduce:** `python3 tests/browser_four_choice_layout.py`

The check builds a temporary v3 static composition with four long choices (including a 26-character option), four flag icons, and the fourth row visible. It serves the generated HTML and local assets over HTTP, opens the composition in headless Chromium, then measures the rendered DOM boxes and text overflow. The fixture is temporary; no episode or dispatch data is changed.

## Result

- **PASS** — Playwright 1.66.1, Chromium 161.0.8219.4
- Viewport: **1080 × 1920 CSS px**, device scale factor 1
- Quiz container: x=70, y=790, width=940, height=400; bottom aligns at y=1190
- Four 940 × 94 px rows, with 6 px vertical gaps:

| Choice | Top–bottom | Text width | Text overflow |
|---|---:|---:|---|
| A | 790–884 | 532 px | none (532 px scroll / client) |
| B | 890–984 | 477 px | none (477 px scroll / client) |
| C | 990–1084 | 504 px | none (504 px scroll / client) |
| D | 1090–1184 | 487 px | none (487 px scroll / client) |

The rows remain within the viewport (x=70–1010) and above the caption band at y=1190. The test also mirrored the reveal animation's worst-case scale (D at 1.06; A/B/C at 0.96): the D box measured x=41.8–1038.2 and y=1087.18–1186.82, still within the viewport and 3.18 px above the caption band. Neither state had row overlap or option-text overflow. The document and body remained exactly 1080 × 1920 with no horizontal or vertical overflow; the Oswald font loaded, the A–D labels were present in order, and Chromium reported no page errors.

The check is local/manual rather than part of the GitHub workflow because that workflow does not install a browser. The script is committed so the browser-backed check can be reproduced where Playwright Chromium is available.
