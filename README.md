# MTVM Workshop Tracker

Tracks public DayZ Workshop items published by **mtvmiles** (SteamID64 `76561198255759143`, app `221100`). The collector pages through the public, game-filtered [creator listing](https://steamcommunity.com/profiles/76561198255759143/myworkshopfiles/?appid=221100&browsefilter=myfiles), then validates each item's creator and game through Steam's `GetPublishedFileDetails` endpoint. Discovery needs no Steam key. Titles and release times come from Steam. The Workshop ID is the stable key.

GitHub schedules fresh collections at **10 AM and 10 PM NST** (01:30 and 13:30 UTC). During daylight saving time these are **11 AM and 11 PM NDT**. Manual dispatch also collects fresh counts. Each successful collection writes [REPORT.md](REPORT.md) and the Actions job summary. Configure the optional `DISCORD_WEBHOOK_URL` Actions secret to deliver totals and top movers to Discord.

## Data

| File | Contents |
|---|---|
| [data/latest.json](data/latest.json) | Latest validated counts, local and UTC times, discovery status, growth and milestones |
| [data/history.jsonl](data/history.jsonl) | Append-only measurements with the legacy fields and each run's hourly slot |
| [data/baseline.json](data/baseline.json) | Original November 27, 2026 pre-update benchmark |
| [data/reported_history.json](data/reported_history.json) | Six user-reported observations from November 23–26, with a subscriber breakdown for November 23 morning |

If the listing is unavailable or pagination is inconsistent, the collector queries the 11 verified seed IDs and every ID in history. An item absent from a successful listing remains tracked and appears in `discovery.unlisted_tracked_ids`. Missing records, invalid statistics, lower cumulative visitor counts, or scope mismatches for tracked IDs fail the job before it publishes a snapshot.

`conversion_pct` is the legacy field for current subscribers divided by cumulative unique item visitors. It is null when visitors are zero. Portfolio counts are sums of item counts, so the same person may be counted on multiple items.

Items are sorted by visitors descending. Each ID keeps its historical subscriber peak and first observed timestamp. A new listing starts with null previous deltas. Latest data carries the complete 24-hour, 7-day, and 30-day comparisons. Each cutoff uses the most recent snapshot at or before the cutoff and within two hours of it. Missing comparisons are null. The portfolio records the change among shared items, the first measured counts from added items, and their measured change since discovery. `total_delta` includes all three components. The milestones cover 100 subscribers on one mod and 300, 500, and 1,000 subscriptions combined.

## Reporting

[Latest visual report](reports/latest.md) contains portfolio cards, all Workshop rows by item visitors, color-coded conversion bars, historical charts, milestone dates, and a release and update timeline. [Summary data](reports/summary.json) provides the same underlying counts and comparisons for automation. Reports are generated with the collector and share its source timestamp. Steam timestamps and observed version changes are listed with their evidence. [Update benchmarks](data/update_benchmarks.json) keeps the verified November 27 baselines linked. Add a verified benchmark and an optional ISO UTC update time there for coordinated releases with known baselines. A missing event time prevents timed window comparisons but does not erase the baseline.

Earlier user-reported observations extend the growth charts and the comparison from November 23 morning. The chart uses observation order to preserve day parts such as morning and evening without assigning clock times. Gold marks user reports and blue marks tracker snapshots. Timed growth comparisons, update comparisons and milestone dates use tracker observations. Earlier per-mod observations show subscriber counts where supplied.

## Repack subscriptions

[Repack report](reports/repacks.md) shows each original mod's direct subscriptions beside subscriptions to confirmed third-party Workshop packs containing it. The repack portfolio total counts each pack once. Subscribers can overlap across packs and original listings, and the totals do not measure individual players or server installations.

Add a confirmed pack's Workshop ID, title, and original mod IDs to the [registry](data/repack_registry.json) after verifying file evidence. [The November 29 audit baseline](data/repack_audit_baseline.json) has date-only precision. Subsequent Steam observations go to `data/repack_history.jsonl` with their actual timestamps.

## Coordinated collection

[Combined report](reports/combined.md) and [combined summary JSON](reports/combined.json) are generated after the first successful coordinated run. The workflow uses a shared Steam request for original mods and confirmed repacks, with parallel batches when more than 50 listings are needed. The run ID and collection slot match in both datasets. Each dataset records when its last relevant API response arrived, so both timestamps are equal when all listings fit in one request.

The combined counts sum unique Workshop listing IDs across both datasets. Pack counts are also shown per original mod and can overlap when one pack includes multiple mods. Steam gives listing-level statistics, so unique people and server installations cannot be deduced.

Both histories and all reports publish in a single GitHub commit. If a fetch, validation, or report generation step fails, the run fails and the last verified set stays published with its original timestamps. The report includes a freshness cutoff.

## Server adoption

[Server adoption report](reports/servers.md) and [JSON summary](reports/servers_summary.json) cover exact Workshop listing IDs in public DayZ server inventories. Each public game endpoint counts once across providers. Direct and indirect installations are attributed from the original and confirmed repack datasets. The combined portfolio links to this report and reports independent freshness. Publisher associations have their own table and never contribute to counts. Offline and missing servers keep their last known matches. Removal requires an online, explicitly complete inventory that omits the ID. Unknown fields are null, and provider peaks retain their stated window.

[DayZMetrics](https://dayzmetrics.com/support) is the preferred public lookup source. [DayZ Beans](https://dayzbeanslauncher.com/metrics) is the secondary verification source. Both provide public ID-based filters, linked for every currently tracked listing. Supported anonymous inventory API contracts and published quotas were not found for those sites. The collector can ingest exact-ID browser-verified inventory observations in [server evidence](data/servers/evidence.json). List each item's canonical Steam link ID and use the actual retrieval time. A cached offline inventory retains its offline status.

Routine GitHub Actions discovery uses the public [DZSA Launcher server feed](https://dayzsalauncher.com/api/v1/launcher/servers/dayz), also used by the [dayz-ctl client](https://github.com/WoozyMasta/dayz-ctl). The collector removes irrelevant rows in memory and stores only matched or previously known servers. It checks robots rules, fetches at most once per two hours, and records blocked or rate-limited responses as unavailable. No provider's full population is inferred from these counts. Country, map, status, rankings and times remain absent if not exposed. Co-listed custom packs are leads for WorkshopCrawler, with no change to the confirmed repack registry.

The server step runs separately from publishing the synchronized subscription data. It records provider coverage even when the feed is blocked. [History](data/servers/history.jsonl) preserves verified observations. The previous, 24-hour, 7-day, 30-day and all-time deltas require comparable coverage. The report expires after four hours. Public lookups cover only listings the providers can see, so the verified count is a lower bound.

## Checking scheduled collection

[Collector runs](https://github.com/mileslocke01/MTVM-Workshop-Tracker/actions/workflows/workshop-tracker.yml) record the schedule or manual dispatch. Match the run ID and slot in `data/latest.json`, the last row of `data/repack_history.jsonl`, and the combined summary to verify a saved pair. GitHub may queue a scheduled run. Use the saved collection timestamp for the report.

The [wait timer](https://github.com/mileslocke01/MTVM-Workshop-Tracker/actions/workflows/workshop-timer.yml) is an optional manual fallback. For a single collection, select **Run workflow** on the collector instead.

## MTVM Workshop Growth prompt

The reporting workflow runs **twice daily at 10 a.m. and 10 p.m. NST**.

> Read the public GitHub repository mileslocke01/MTVM-Workshop-Tracker. Prefer its main commit SHA so that data/latest.json, reports/summary.json and report artwork are all from one commit. Verify that summary.collected_at and collection_run_id match data/latest.json, the snapshot is for Steam creator 76561198255759143 and DayZ app 221100, the item IDs are unique, and portfolio totals sum the verified rows. Include every newly discovered verified mod, including mods with zero subscribers. Never infer removal from a failed response. Always use the source collection timestamp in America/St_Johns, including seconds. A snapshot older than fresh_until (two hours) is stale. Suppress stale scheduled notifications and explicitly label stale statistics in any requested manual report.
>
> For scheduled delivery compare with the last delivered report when its snapshot is known. Otherwise use the verified 12h comparison in summary.json. If unavailable, identify the exact earlier snapshot used and the shorter window. Notify for a verified subscription or favorite gain or loss, a gain of at least five item visitors across the portfolio or on one mod, a newly tracked listing, an observed version update, a new all-time subscriber peak, or a newly reached milestone within the comparison window. Skip unchanged, duplicate, unavailable and trivial scheduled results. A requested manual report always includes the full report even if nothing changed.
>
> Lead with the exact Newfoundland collection date and time, then embed reports/overview.svg for the numerical cards. Show net subscriptions, unique item visitors and favorites versus the previous verified collection, overall ratio and tracked mod count. Include the full table in visitors-descending order with columns Mod | Visitors | Subscribers | Favorites | Conversion, signed changes in parentheses by the values, a combined row, one decimal place for all ratios, and labels on new rows. Item sums may count the same person across mods. Conversion means current subscriptions divided by cumulative item visitors and is descriptive.
>
> Embed reports/conversion.svg, reports/growth.svg, and reports/milestones.svg from the same commit with Markdown image links to raw.githubusercontent.com, and link to reports/latest.md from that commit. Use the existing conversion bands and order. Include previous collection, 24h, 7d, 30d and all-time comparisons when covered. Separate matched-mod growth, initial counts from newly tracked mods, and their later growth. Include progress, remaining counts, the individual leader, first observed achievement dates when available, and the next portfolio target. Briefly identify meaningful gains, losses, peaks, ratios and portfolio trend. Qualify ratios under 30 visitors. Put reported update changes alongside the last verified pre-update observation and show 24h, 48h, 72h, 7d and 30d values only where summary.json has a verified match. Use the preserved November 27 benchmark for 408, 50, 300WM and 3006, and label their update times as unverified until confirmed. Never estimate missing time windows, invent a subscriber change or present a server installation count.
>
> Use reported_history.comparison for growth from the first user-reported observation, including the existing-mod and new-release subscriber contributions when available. Label the comparison by its original local date and day part or minute. Keep it separate from exact tracker windows, and preserve the user-reported source of the earlier chart series and timeline events.
