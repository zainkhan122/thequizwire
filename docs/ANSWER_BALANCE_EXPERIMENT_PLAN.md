# Answer-position experiment plan — not activated

**Status:** Proposed plan only. This document does not authorize or trigger dispatch, publishing, or an experiment.

## Schedule and design

| Phase | Plan |
|---|---|
| Clean current-three-choice baseline | 3-choice control only, 1–14 January 2027 |
| Planned experiment start | 15 January 2027 at 19:00 `America/New_York` |
| Control | 3 choices |
| Treatment | 4 choices |
| Assignment | Alternate control and treatment on the same publishing slot; keep the series rotation the same between arms |
| Minimum sample | At least 15 videos in each arm |

The baseline and experiment dates are planning dates, not scheduled posts. No dispatch or publishing action is performed by this document.

## Pre-activation gates

All gates must be satisfied before anyone activates the experiment:

1. **Four-choice browser layout QA — PASS.** The static and reveal-scale layout check is documented in [`FOUR_CHOICE_BROWSER_QA.md`](FOUR_CHOICE_BROWSER_QA.md).
2. **Read-only rolling-20 simulation — PASS on the selected inventory.** [`ANSWER_BALANCE_SIMULATION.md`](ANSWER_BALANCE_SIMULATION.md) replays 12 published episodes as fixed history, followed by all 65 ready episodes in picker priority. The 3-choice arm is seeded with the 12 published 3-choice letters; the 4-choice arm starts clean because there is no published 4-choice history. The rolling allocator checks all 46 full windows in the 65-row forward sequence. Its worst windows are 7/20 for seeded 3-choice and 5/20 for 4-choice, both under the 8/20 (40%) cap. Clean-start 3-choice is included as sensitivity only.
3. **Orchestrator approval — PENDING.** Obtain explicit approval before activation.

Until all three gates are satisfied, the experiment must remain inactive. In particular, the simulation result is evidence for this repository inventory and ordering only; it does not itself authorize a launch.

## Measurement (prepared, inactive)

`docs/EXPERIMENT_MEASUREMENT.md` defines the optional ledger assignment fields, GA4 UTM template, and platform-only arm rollups. The UTM URL is recorded as `not_placed`; it is not added to post copy. No episode assignment is present until activation is explicitly approved.

## Operational guardrails

- Keep the control and treatment in the same time slot and preserve the same series rotation.
- Alternate 3-choice control and 4-choice treatment; do not change dispatch cadence as part of this plan.
- Collect at least 15 videos per arm before treating the comparison as meeting its planned minimum sample.
- Do not include the 14 calendar prompts in the simulation or experiment inventory until each has a stable episode ID and an authored option set.
- Do not treat the six currently eligible episodes as additional inventory; they are already included in the 65-row forward sequence and are listed separately only as the immediate eligible subset.

## Activation record

- Experiment activated: **No**
- Dispatch or publishing enabled by this plan: **No**
- Orchestrator approval: **Pending**
