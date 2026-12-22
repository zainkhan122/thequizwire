# Long-form 16:9 ("Quiz + Why") — how it works

Decisions (owner, 2026-11-29): weekly series-only compilations of 11 questions, am_michael, explanations kept; long videos are the
channel's public face; a **native 16:9 composition** (the vertical Short is never embedded in the wide frame).

## Pipeline
1. `render.yml` (input `wide`, default on) runs `reelkit/episode.sh <ep> wide` after the vertical gates: same timeline, `QW_FORMAT=wide`
   layout (engine/layout.py: info column x 80–940, full-bleed map, camera anchor [1260,560], base projection fitted to the short map box
   about the anchor + `K_WIDE` 0.85). Release gets `<STEM>.wide.mp4` / `.wide.jpg`; artifact `wide-N` carries snapshots.
   The vertical output is byte-identical with or without the stage.
2. `reelkit/longform.py spec <slug> --series <s> <episodes…>` → `longform/<slug>.json` (release tags filled from dispatch/daily.json:
   daily renders are tagged `daily-<date>`; anything else via `--tag <id>=<tag>`).
3. `longform.yml` (input `spec`) → `longform.py build --fetch` → release `longform-<slug>`: `<slug>.mp4` (intro 2.4 s → [bumper 1.4 s →
   question]×N → outro 6 s, one concat re-encode, crf 20), `<slug>.jpg` 1280×720 thumbnail, `chapters.txt`, `description.md`, `manifest.json`
   (sources + sha of every input). A missing wide render is a hard error — never fewer questions than the title promises.
4. Live compilation publishing is disabled. `longform-publish.yml` fails closed, and `reelkit/longform_publish.py` accepts only `--dry-run`; the separate build workflow still creates a Release asset. Measured: 2-question smoke ≈ 2 min on the free runner.

## Gotchas
- Only episodes rendered after 2026-11-29 have wide masters; older published Shorts must be re-rendered (`cloud.py render --tag …`).
- shapelint Q25 (cue words / research VO anchors must exist in the narration) exists because reworded hooks killed four backlog renders.
