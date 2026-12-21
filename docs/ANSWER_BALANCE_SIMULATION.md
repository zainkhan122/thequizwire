# Correct-answer letter balance simulation

Reproduce from the repository root with `python3 tools/simulate_answer_balance.py`.

## Dataset and sequence

- **v3 episode files:** 77 (stored choices: 3 choice(s) × 77).
- **Status:** published=12, ready=65.
- **Ready backlog:** 65 `status=ready` files; 6 are currently eligible under `tools/daily_pick.py`'s ledger/pending filter. These are a subset of the v3 files above, not additional episodes.
- **Dispatch state:** 59 unique v3 files appear in `dispatch/daily.json`; `dispatch/pending.json` has 0 row(s).
- **Additional backlog manifest:** 0 row(s) supplied to this run.
- **Order:** first occurrence in dispatch/daily.json by date; remaining v3 files by topic ship-by, series, episode number, path; extra manifest rows in file order.

This checkout has no separate machine-readable episode backlog manifest beyond the ready episode files and dispatch queue. `config/calendar.json` contains 14 event-angle prompts, but not episode IDs or option sets; it is not counted as an authored-episode backlog here and may overlap existing questions. If a different, additional episode backlog was intended, pass it as an ordered JSON array of `{"series": "...", "id": "..."}` rows with `--extra-backlog`; the script rejects duplicate IDs.

## Stored positions (unchanged repository data)

- Distribution: **A=9, B=20, C=48** across 77 episodes.
- Worst rolling-20: **20/20 (100%)**, window positions 12–31 (C=20). The stored pre-contract positions do not pass the 8/20 cap.

## Counterfactual balanced replay

Each arm starts with an empty simulated history and replays the same stable question IDs in the order above. The correct source answer is kept attached to its option through the deterministic SHA-256 shuffle. No episode file is changed. The four-choice arm uses a simulation-only fourth distractor where needed; it tests letter placement, not the quality or approval of that distractor.

A rolling-20 window may contain at most **8** instances of any one letter (40% cap). Every full window is checked.

| Arm | Correct-letter counts | Worst rolling window | Result |
|---|---|---:|---|
| 3 choices | A=26, B=25, C=26 | 8/20 (40%) | PASS |
| 4 choices | A=19, B=19, C=20, D=19 | 6/20 (30%) | PASS |

**Rolling windows checked:** 58 per arm; the counterfactual replay meets the cap in both arms.

### Exact replay sequences

- **3-choice:** `CBACBAACBCABBACBACABCACBCBAACBABCBCABACABCBCABCACABABCBACBACBACBCACABABCBCACA`
- **4-choice:** `CDBABDACBCADDABCDBACBACDCBADCADBABCDDACBBCADDBCADCBADBACBDACBADCBACDCDABDBCAC`

The stored distribution above is intentionally reported separately: this simulation proves the proposed allocator's counterfactual output over this inventory, but it does not retroactively rebalance already-rendered or published episodes. No live experiment, dispatch, or publishing action is performed by this tool.
