# Correct-answer letter balance simulation

Reproduce from the repository root with `python3 tools/simulate_answer_balance.py`.

## Inventory and replay order

- **Unique v3 episodes:** 77 total: 12 published historical baseline + 65 ready forward acceptance rows.
- **Stored choices:** 3 choice(s) × 77.
- **Current ready eligibility:** 6 of 65 ready rows pass the ledger/pending filter; the pending queue contains 0 row(s). The eligible rows are a subset of the 65, not extra episodes.
- **Order:** status=published v3 episodes by dispatch/ledger.json YouTube publish timestamp (published_at, then sent_at, then due_at), followed by every status=ready v3 episode in tools/daily_pick.py priority order: topic ship-by, latest scheduled/sent due_at for the series, episode number, then repository path.
- Each v3 question ID appears once in the 77-row inventory. The 14 `config/calendar.json` prompts are excluded until they have episode IDs and option sets; no separate backlog manifest is used.

### Published historical baseline

These are fixed observed positions, not counterfactually reassigned.

| Publish order | Publish timestamp (ledger) | Question ID | Stored letter |
|---:|---|---|:---:|
| 1 | 2026-10-16T12:16:04.093Z | `qw:geo-blitz:ep10-nile-basin-countries` | B |
| 2 | 2026-10-16T13:00:36.889Z | `qw:geo-blitz:ep11-budapest-buda-pest` | B |
| 3 | 2026-10-16T13:04:54.767Z | `qw:geo-blitz:ep12-coldest-desert-antarctica` | B |
| 4 | 2026-10-16T13:25:04.669Z | `qw:geo-blitz:ep13-southern-alps-new-zealand` | B |
| 5 | 2026-10-16T14:04:53.400Z | `qw:geo-blitz:ep14-most-time-zones-france` | C |
| 6 | 2026-10-16T15:07:05.525Z | `qw:sports-sprint:ep09-basketball-invented-springfield` | B |
| 7 | 2026-10-16T15:55:03.675Z | `qw:sports-sprint:ep10-grand-slam-on-grass-wimbledon` | A |
| 8 | 2026-10-17T13:03:15.101Z | `qw:wild-files:ep07-arctic-tern-migration` | B |
| 9 | 2026-10-17T13:25:04.220Z | `qw:wild-files:ep08-most-wild-tigers-india` | B |
| 10 | 2026-10-17T13:36:05.934Z | `qw:wild-files:ep09-galapagos-penguin-equator` | B |
| 11 | 2026-10-17T23:00:23.522Z | `qw:geo-blitz:ep15-no-rivers-saudi-arabia` | B |
| 12 | 2026-10-18T16:01:27.020Z | `qw:sports-sprint:ep11-first-modern-olympics-athens` | B |

### Ready forward acceptance sequence

The ordered rows below are the exact 65-episode picker-priority sequence. The `eligible now` rank is a filtered view of this list; it does not add or replay an episode a second time.

| Picker position | Question ID | Ship by | Eligible now | Stored | Seeded 3-choice | Clean 3-choice | 4-choice |
|---:|---|---|---:|:---:|:---:|:---:|:---:|
| 1 | `qw:geo-blitz:ep18-newest-un-member` | 2026-10-24 | — | B | A | A | A |
| 2 | `qw:sports-sprint:ep14-cricket-world-cup-wins` | 2026-10-27 | — | B | C | C | C |
| 3 | `qw:body-brain:ep04-tallest-men-netherlands` | 2026-10-28 | — | A | C | B | D |
| 4 | `qw:wild-files:ep10-komodo-dragons-indonesia` | 2026-10-28 | — | A | A | C | B |
| 5 | `qw:geo-blitz:ep16-longest-border-canada-usa` | 2026-10-28 | — | A | C | B | B |
| 6 | `qw:sports-sprint:ep12-most-world-cups-brazil` | 2026-10-28 | — | A | A | A | D |
| 7 | `qw:body-brain:ep05-first-heart-transplant` | 2026-10-29 | — | B | C | B | C |
| 8 | `qw:body-brain:ep06-most-stroke-deaths-china` | 2026-10-29 | — | C | A | C | A |
| 9 | `qw:geo-blitz:ep20-coldest-capital-ulaanbaatar` | 2026-10-30 | — | C | A | A | B |
| 10 | `qw:geo-blitz:ep21-most-lakes-canada` | 2026-10-31 | — | C | C | A | D |
| 11 | `qw:sports-sprint:ep13-first-marathon-greece` | 2026-11-01 | — | A | A | B | A |
| 12 | `qw:sports-sprint:ep17-first-olympic-gold-connolly` | 2026-11-01 | — | C | B | C | C |
| 13 | `qw:wild-files:ep13-most-wild-lions-tanzania` | 2026-11-02 | — | C | C | A | A |
| 14 | `qw:wild-files:ep14-fastest-animal-peregrine` | 2026-11-02 | — | C | B | B | B |
| 15 | `qw:geo-blitz:ep19-coldest-inhabited-oymyakon` | 2026-11-02 | — | B | C | C | C |
| 16 | `qw:sports-sprint:ep16-most-olympics-hosted-usa` | 2026-11-02 | — | C | A | A | D |
| 17 | `qw:wild-files:ep12-polar-bears-penguins` | 2026-11-03 | — | A | B | B | A |
| 18 | `qw:geo-blitz:ep22-most-oil-venezuela` | 2026-11-03 | — | C | B | C | B |
| 19 | `qw:geo-blitz:ep23-most-tsunamis-pacific` | 2026-11-04 | — | C | B | A | C |
| 20 | `qw:body-brain:ep08-most-doctors-cuba` | 2026-11-06 | — | C | B | B | D |
| 21 | `qw:sports-sprint:ep18-most-world-cup-goals-mbappe` | 2026-11-06 | — | C | A | C | A |
| 22 | `qw:wild-files:ep15-longest-living-animal-greenland-shark` | 2026-11-08 | — | C | C | C | C |
| 23 | `qw:geo-blitz:ep24-most-time-zones-france` | 2026-11-09 | — | C | B | B | D |
| 24 | `qw:body-brain:ep09-first-vaccine-england-jenner` | 2026-11-10 | — | C | A | A | B |
| 25 | `qw:sports-sprint:ep19-most-medals-winter-olympics-2026-norway` | 2026-11-11 | — | C | C | B | B |
| 26 | `qw:geo-blitz:ep25-most-pyramids-sudan` | 2026-11-12 | — | C | C | C | D |
| 27 | `qw:body-brain:ep07-most-diabetes-china` | 2026-11-13 | — | C | A | A | C |
| 28 | `qw:wild-files:ep16-most-camels-somalia` | 2026-11-13 | — | C | C | C | A |
| 29 | `qw:body-brain:ep10-first-anaesthesia-boston-ether` | 2026-11-14 | — | C | A | A | B |
| 30 | `qw:sports-sprint:ep15-first-davis-cup-boston` | 2026-11-15 | — | C | A | A | D |
| 31 | `qw:sports-sprint:ep20-most-rugby-world-cups-south-africa` | 2026-11-15 | — | C | A | B | A |
| 32 | `qw:body-brain:ep12-first-insulin-injection-toronto` | 2026-11-16 | — | C | B | B | C |
| 33 | `qw:geo-blitz:ep26-longest-coastline-canada` | 2026-11-16 | — | C | C | A | A |
| 34 | `qw:body-brain:ep11-stethoscope-invented-paris-laennec` | 2026-11-17 | — | C | B | B | B |
| 35 | `qw:geo-blitz:ep27-flattest-country-maldives` | 2026-11-17 | — | C | C | C | C |
| 36 | `qw:geo-blitz:ep28-river-most-water-amazon` | 2026-11-22 | — | C | A | A | D |
| 37 | `qw:body-brain:ep16-who-discovered-penicillin-britain-fleming` | 2026-11-24 | — | C | B | B | A |
| 38 | `qw:wild-files:ep18-loudest-animal-sperm-whale` | 2026-11-24 | — | C | B | C | B |
| 39 | `qw:wild-files:ep17-longest-flight-without-landing-swift` | 2026-11-30 | — | C | C | A | C |
| 40 | `qw:geo-blitz:ep17-deepest-lake-baikal` | 2026-12-05 | — | A | B | B | D |
| 41 | `qw:sports-sprint:ep21-first-f1-championship-race-silverstone` | 2026-12-06 | — | C | A | C | A |
| 42 | `qw:geo-blitz:ep29-most-islands-sweden` | 2026-12-12 | — | C | B | C | C |
| 43 | `qw:wild-files:ep19-biggest-eyes-colossal-squid` | 2026-12-14 | — | C | C | C | D |
| 44 | `qw:sports-sprint:ep22-table-tennis-invented-england` | 2026-12-16 | — | B | B | B | B |
| 45 | `qw:body-brain:ep13-most-coffee-per-person-finland` | 2026-12-18 | — | C | A | B | B |
| 46 | `qw:geo-blitz:ep30-highest-capital-la-paz` | 2026-12-20 | — | B | C | A | D |
| 47 | `qw:body-brain:ep14-first-x-ray-germany-roentgen` | 2026-12-22 | — | B | C | C | C |
| 48 | `qw:wild-files:ep20-most-bird-species-colombia` | 2026-12-31 | — | C | C | C | A |
| 49 | `qw:geo-blitz:ep31-largest-landlocked-kazakhstan` | 2026-12-31 | — | B | A | A | B |
| 50 | `qw:sports-sprint:ep23-most-olympic-hockey-golds-india` | 2026-12-31 | — | C | A | A | D |
| 51 | `qw:body-brain:ep15-most-tea-per-person-turkey` | 2027-01-15 | — | C | A | B | A |
| 52 | `qw:wild-files:ep21-strongest-bite-saltwater-crocodile` | 2027-01-15 | — | C | B | B | C |
| 53 | `qw:geo-blitz:ep32-eight-thousanders-nepal` | 2027-01-15 | — | B | C | A | A |
| 54 | `qw:geo-blitz:ep33-wettest-place-mawsynram-india` | 2027-01-15 | — | C | B | B | B |
| 55 | `qw:sports-sprint:ep24-first-world-cup-uruguay` | 2027-01-15 | — | C | A | A | C |
| 56 | `qw:body-brain:ep17-most-centenarians-japan` | 2027-01-20 | 1 | C | A | A | D |
| 57 | `qw:wild-files:ep23-smallest-bird-bee-hummingbird-cuba` | 2027-01-20 | — | C | B | B | A |
| 58 | `qw:geo-blitz:ep34-river-crosses-equator-twice-congo` | 2027-01-20 | — | C | B | C | B |
| 59 | `qw:sports-sprint:ep26-first-winter-olympics-chamonix-france` | 2027-01-20 | — | C | C | A | C |
| 60 | `qw:wild-files:ep24-most-wild-rhinos-south-africa` | 2027-01-25 | 2 | C | B | B | D |
| 61 | `qw:geo-blitz:ep35-largest-island-greenland` | 2027-01-27 | 3 | C | A | C | A |
| 62 | `qw:sports-sprint:ep27-most-olympic-football-golds-hungary` | 2027-01-29 | 4 | C | C | C | C |
| 63 | `qw:wild-files:ep22-deepest-diving-mammal-cuviers-beaked-whale` | 2027-01-31 | 5 | C | B | C | D |
| 64 | `qw:sports-sprint:ep25-first-olympic-flame-amsterdam` | 2027-02-06 | 6 | B | B | B | B |
| 65 | `qw:wild-files:ep11-most-elephants-botswana` | 9999-12-31 | — | A | C | C | B |

### Six currently eligible episodes (immediate picker window)

This is the current ledger/pending-eligible subset, shown in picker priority. Each entry refers to its existing row above; the simulated letters are the same single-replay assignments, not a second run.

| Eligible rank | Position in 65-row sequence | Ship by | Question ID | Stored | Seeded 3-choice | Clean 3-choice | 4-choice |
|---:|---:|---|---|:---:|:---:|:---:|:---:|
| 1 | 56 | 2027-01-20 | `qw:body-brain:ep17-most-centenarians-japan` | C | A | A | D |
| 2 | 60 | 2027-01-25 | `qw:wild-files:ep24-most-wild-rhinos-south-africa` | C | B | B | D |
| 3 | 61 | 2027-01-27 | `qw:geo-blitz:ep35-largest-island-greenland` | C | A | C | A |
| 4 | 62 | 2027-01-29 | `qw:sports-sprint:ep27-most-olympic-football-golds-hungary` | C | C | C | C |
| 5 | 63 | 2027-01-31 | `qw:wild-files:ep22-deepest-diving-mammal-cuviers-beaked-whale` | C | B | C | D |
| 6 | 64 | 2027-02-06 | `qw:sports-sprint:ep25-first-olympic-flame-amsterdam` | B | B | B | B |

The immediate subset has 6 rows, fewer than a full rolling-20 window; the cap is evaluated across the full forward sequence, not on this subset alone.

## Stored positions (unchanged repository data)

| Portion | Episodes | Current correct-letter positions |
|---|---:|---|
| Published historical baseline | 12 | A=1, B=10, C=1 |
| Ready forward inventory | 65 | A=8, B=10, C=47 |
| Combined unique inventory | 77 | A=9, B=20, C=48 |

## Rolling-window allocator and acceptance results

The allocator is `rolling-least-used-v1`: for each option-count arm it selects the least-used correct letter in the most recent **19** valid same-count answers, with a question-ID SHA-256 tie-break. Older imbalance therefore decays instead of forcing a large catch-up run. The seeded primary uses the actual published history for matching option counts; the 4-choice arm starts clean because the historical baseline contains no four-choice episode.

Acceptance is checked on every full rolling-20 window wholly within the 65-row forward sequence (cap **8/20**, 40%). The fixed historical baseline is reported and seeds the allocator, but is not itself retested as a future acceptance window.

| Primary arm | Matching published seed | Forward letter counts | Worst forward rolling window | Result |
|---|---:|---|---|---|
| 3 choices | 12 | A=22, B=21, C=22 | 7/20 (35%), positions 1–20 (A=7, B=6, C=7) | PASS |
| 4 choices | 0 | A=16, B=17, C=16, D=16 | 5/20 (25%), positions 1–20 (A=5, B=5, C=5, D=5) | PASS |

**Full forward windows checked:** 46 per primary arm. The seeded 3-choice acceptance result is PASS; the clean-start 4-choice result is PASS.

### Clean-start sensitivity (3 choices only)

With no historical letters seeded, the 3-choice forward distribution is **A=21, B=22, C=22**; worst rolling window **7/20 (35%), positions 1–20 (A=7, B=7, C=6)** — PASS. This is sensitivity only, not the primary acceptance result.

### Exact forward answer-letter sequences

- **3-choice, historically seeded (primary):** `ACCACACAACABCBCABBBBACBACCACAAABCBCABBCBABCBACCCAAABCBAABBCBACBBC`
- **3-choice, clean-start sensitivity:** `ACBCBABCAABCABCABCABCCBABCACAABBABCABCABCCCBBACCAABBABAABCABCCCBC`
- **4-choice, clean start (primary):** `ACDBBDCABDACABCDABCDACDBBDCABDACABCDABCDACDBBDCABDACABCDABCDACDBB`

The four-choice arm uses a simulation-only fourth distractor where needed; this tests answer-letter placement, not distractor quality. No episode file is changed.

## Experiment-plan gate status

The experiment remains **documentation only**. Four-choice browser layout QA is recorded as passing in `docs/FOUR_CHOICE_BROWSER_QA.md`. The seeded rolling-20 simulation must pass, and orchestrator approval is still required before activation. This simulator does not activate an experiment, dispatch content, or publish anything.
