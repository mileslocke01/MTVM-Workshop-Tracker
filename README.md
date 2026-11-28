# MTVM Workshop Tracker

Tracks public DayZ Workshop items published by **mtvmiles** (SteamID64 `76561198255759143`, app `221100`). The collector pages through the public, game-filtered [creator listing](https://steamcommunity.com/profiles/76561198255759143/myworkshopfiles/?appid=221100&browsefilter=myfiles), then validates each item's creator and game through Steam's `GetPublishedFileDetails` endpoint. Discovery needs no Steam key. Titles and release times come from Steam. The Workshop ID is the stable key.

The hourly GitHub Actions target is **:15 America/St_Johns**. Newfoundland's standard and daylight offsets both put that slot at **:45 UTC**. The **:27 Newfoundland** trigger retries the same slot if the primary run did not save it. Workflow dispatch remains available on the default branch. The two scheduled triggers and manual runs share one concurrency group. A saved slot or workflow run ID is skipped, and saves use a non-forced push. A delayed run records its real collection time and covers the then-current slot.

## Data

| File | Contents |
|---|---|
| [data/latest.json](data/latest.json) | Latest validated counts, local and UTC times, discovery status, growth and milestones |
| [data/history.jsonl](data/history.jsonl) | Append-only measurements with the legacy fields and each run's hourly slot |
| [data/baseline.json](data/baseline.json) | Original November 27, 2026 pre-update benchmark |

If the listing is unavailable or pagination is inconsistent, the collector queries the 11 verified seed IDs and every ID in history. An item absent from a successful listing remains tracked and appears in `discovery.unlisted_tracked_ids`. Missing records, invalid statistics, lower cumulative visitor counts, or scope mismatches for tracked IDs fail the job before it publishes a snapshot.

`conversion_pct` is the legacy field for current subscribers divided by cumulative unique item visitors. It is null when visitors are zero. Portfolio counts are sums of item counts, so the same person may be counted on multiple items.

Items are sorted by visitors descending. Each ID keeps its historical subscriber peak and first observed timestamp. A new listing starts with null previous deltas. Latest data carries the complete 24-hour, 7-day, and 30-day comparisons. Each cutoff uses the most recent snapshot at or before the cutoff and within two hours of it. Missing comparisons are null. The portfolio records the change among shared items, the first measured counts from added items, and their measured change since discovery. `total_delta` includes all three components. The milestones cover 100 subscribers on one mod and 300, 500, and 1,000 subscriptions combined.

## Checking the schedule

[Actions](https://github.com/mileslocke01/MTVM-Workshop-Tracker/actions/workflows/workshop-tracker.yml) shows the run event and job output. A scheduled snapshot is confirmed by a successful run with event `schedule`, the corresponding data commit, and matching `collection_run_id`. The [scheduled-runs API](https://api.github.com/repos/mileslocke01/MTVM-Workshop-Tracker/actions/runs?event=schedule) distinguishes a missing dispatch from a failed job. GitHub can delay or drop scheduled events. The second trigger covers isolated missed runs, and a repository-wide dispatch outage can affect both. [GitHub schedule reference](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

A Cloudflare Workers Free cron trigger is an independent dispatch option. Schedule it at `:45 UTC` and call GitHub's workflow dispatch API for `workshop-tracker.yml` on `main`. The Worker would need a repository-scoped credential with **Actions: write**, stored as a Worker secret. It can share the same collector and deduplication. This option requires a separately authorized Cloudflare account and GitHub credential. [Cloudflare cron](https://developers.cloudflare.com/workers/configuration/cron-triggers/) and [GitHub workflow dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)

## MTVM Workshop Growth prompt

Keep the existing 8 AM and 8 PM `America/St_Johns` schedule.

> Read the current `data/latest.json` on `main` in `mileslocke01/MTVM-Workshop-Tracker` through GitHub. Use `data/history.jsonl` for older measurements when needed and `data/baseline.json` for the original pre-update benchmark. Check that the snapshot is less than two hours old, newer than the last processed snapshot when known, and sourced from the Steam Workshop API for creator `76561198255759143` and DayZ app `221100`. For legacy snapshots without `app_id`, use them only as historical reference. Confirm the totals match the item rows.
>
> Include every verified item in the snapshot and identify it by Workshop ID. Use its current Steam title. Report the collection time in Newfoundland, portfolio totals, and item subscribers, cumulative unique visitors, favorites, subscriber peaks, and subscriber-to-visitor ratio to one decimal. Sort any mod table by visitors descending. The ratio describes current subscribers divided by cumulative unique item visitors. Portfolio totals sum item counts.
>
> Read per-item changes and `portfolio_changes` for the previous collection, 24 hours, 7 days, and 30 days where available. State the comparison timestamp when useful. Use `comparable_delta` for growth among items present at both measurements. Check `first_seen_at` for listings discovered since the previous report, even if `new_items` is empty. Report their `initial_counts` and later measured growth separately. A title change for an existing ID is a rename. Flag discovery fallback or unlisted tracked IDs when relevant. Report milestones for the leading individual mod toward 100 subscribers and the portfolio toward 300, 500, and 1,000. Include current counts, subscriptions remaining, and percent complete.
>
> Notify only about meaningful verified growth, a newly discovered release, or a milestone since the previous report. Suppress delivery for stale, invalid, unavailable, unchanged, or trivial results. Never estimate missing counts or infer server installations. Link to the data used.
