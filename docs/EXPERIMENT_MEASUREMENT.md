# Experiment measurement and UTM conventions

## Current mode

- Landing URL: `https://thequizwire.com/`.
- Analytics platform: GA4; this phase reports **platform metrics only**.
- Link placement: **none**. The tracked URL is prepared in the ledger but is not inserted into captions, descriptions, or first comments. Its ledger status is `not_placed`, so it must not be treated as a click or conversion.
- No experiment assignments are activated by this instrumentation. The answer-balance plan remains documentation-only pending orchestrator approval.

## UTM template

For each scheduled post, `reelkit/experiment_tracking.py` creates a GA4-compatible URL and stores it under `ledger.posts[].measurement.utm`:

| Parameter | Value |
|---|---|
| `utm_source` | Platform slug (`youtube`, `instagram`, `facebook`, `threads`, or `twitter`) |
| `utm_medium` | `organic_social` |
| `utm_campaign` | Experiment ID when assigned; otherwise `thequizwire-organic` |
| `utm_content` | Episode slug plus assigned arm, or the descriptive choice-count variant |
| `utm_term` | Series slug |
| `utm_id` | Experiment ID, only when assigned |

The URL is only **prepared**. Since the current copy policy forbids post links and no profile-link placement was selected, `measurement.utm.status` stays `not_placed`; clicks are not measurable in this mode.

## Optional assignment metadata

When an experiment is explicitly approved, add an `experiment` object to each assigned episode's `episode.json`:

```json
"experiment": {
  "id": "<approved experiment slug>",
  "arm": "<control or treatment>",
  "variant": "<variant label>"
}
```

Do not add this object to episodes until approval and the assignment schedule are authorized. The option count is also recorded separately as `quiz_option_count`; it describes the creative and does not by itself assign an experiment arm.

The publishing ledger records the experiment ID, arm, variant, option count, GA4 UTM fields, link-placement status, and scheduled local slot/time zone. Buffer and direct-YouTube uploads use the same record format. Existing ledger rows are not retroactively assigned.

## Reported social funnel

`tools/stats.py` aggregates assigned, sent posts in `dispatch/stats_summary.json#experiments` by experiment → arm → platform → reported metric. Each channel group includes assigned-post count, count with metric snapshots, median current score, median first-24-hour/24-hour/7-day movement, and median comments/reactions/shares. It only compares like-for-like platform and metric groups. The existing Buffer Insights snapshots (with public YouTube-page views as fallback) remain the source; no GA4 website events are fetched or inferred.
