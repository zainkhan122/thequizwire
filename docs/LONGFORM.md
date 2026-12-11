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
4. `longform-publish.yml` reads the copy (including the exact `chapters.txt` timestamps), uploads the master directly to YouTube with its scheduled publish time, and schedules Facebook/Instagram against a public, content-addressed GitHub Release asset. Before any schedule write it verifies the public asset unauthenticated, requires Buffer to accept it as a temporary draft (then deletes the draft), and scans the selected channel queues. Measured: 2-question smoke ≈ 2 min on the free runner.

## Weekly category rotation and deduplication
`longform-publish.yml` reads the latest `dispatch/ledger.json` before media hosting or schedule writes. The weekly quiz-compilation order is **Geo Blitz → Wild Files → Sports Sprint → Body & Brain** (the feed order in `docs/VARIETY.md`; Geo Stories is a separate story format). The publisher refuses an out-of-turn category, rejects source overlap with any active/sent compilation, and fails closed if the ledger lacks enough source metadata to verify that comparison.

A release-aware guard scans the complete GitHub Releases inventory and reads every compilation manifest. It requires the selected release tag to contain the exact requested slug and source list, and blocks a second release with that slug or any other compilation release reusing one of its source episodes. Missing, malformed, or unreadable release metadata stops publication. Separately, any `scheduled`, `sending`, `sent`, or `published` ledger row for the same slug is a hard duplicate stop; do not silently retry a partially completed run—reconcile the remote post(s) and ledger manually. New ledger rows record `series` and `source_episodes` for future source-level checks.

## Gotchas
- Only episodes rendered after 2026-11-29 have wide masters; older published Shorts must be re-rendered (`cloud.py render --tag …`).
- shapelint Q25 (cue words / research VO anchors must exist in the narration) exists because reworded hooks killed four backlog renders.
