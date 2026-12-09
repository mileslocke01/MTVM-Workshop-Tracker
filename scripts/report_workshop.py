"""Build verified 13-section Workshop reports, enforce delivery rules, and notify Discord."""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import compact_report

if __package__:
    from .collect_workshop import APP_ID, CREATOR, ratio, timestamp, utc_stamp
    from .render_workshop import (
        local_date, markdown_clean, percent, reported_growth_section,
        signed, signed_decimal, triplet,
    )
    from .workshop_report_data import (
        AFTER_UPDATE, CONVERSION_BANDS, LOCAL, MIN_VISITORS,
        classify_run_status, evaluate_notification, load_delivery_state,
        save_delivery_state, scheduled_delivery_slot, summarize_conversion_bands,
        verify_snapshot_bundle, checkpoint_text,
    )
else:
    from collect_workshop import APP_ID, CREATOR, ratio, timestamp, utc_stamp
    from render_workshop import (
        local_date, markdown_clean, percent, reported_growth_section,
        signed, signed_decimal, triplet,
    )
    from workshop_report_data import (
        AFTER_UPDATE, CONVERSION_BANDS, LOCAL, MIN_VISITORS,
        classify_run_status, evaluate_notification, load_delivery_state,
        save_delivery_state, scheduled_delivery_slot, summarize_conversion_bands,
        verify_snapshot_bundle, checkpoint_text,
    )

REPO = os.environ.get("GITHUB_REPOSITORY", "mileslocke01/MTVM-Workshop-Tracker")
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$", re.I)
METRICS = (("subscribers", "Subscriptions"), ("visitors", "Item visitors"), ("favorites", "Favorites"))
SHORT_PERIODS = (
    ("previous", "Previous collection"),
    ("24h", "Last 24 hours"),
    ("7d", "Last 7 days"),
    ("30d", "Last 30 days"),
    ("all_time", "Since first tracker snapshot"),
)


def resolve_commit_sha(explicit_sha=None):
    """Return validated 40-char SHA for immutable raw/blob links, falling back to GITHUB_SHA or main."""
    candidate = (explicit_sha or os.environ.get("GITHUB_SHA") or "").strip()
    return candidate if COMMIT_SHA_PATTERN.match(candidate) else "main"


def raw_url(commit_sha, relative_path):
    return f"https://raw.githubusercontent.com/{REPO}/{commit_sha}/{relative_path.lstrip('/')}"


def blob_url(commit_sha, relative_path):
    return f"https://github.com/{REPO}/blob/{commit_sha}/{relative_path.lstrip('/')}"


def fetch_workflow_runs(token, workflow="workshop-tracker.yml", per_page=10):
    """Best-effort inspection of recent workflow runs for undispatched/queued/failed run reporting."""
    if not token:
        return []
    url = f"https://api.github.com/repos/{REPO}/actions/workflows/{workflow}/runs?per_page={per_page}"
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "MTVM-Workshop-Tracker/1.1",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=10) as response:
            return json.load(response).get("workflow_runs", [])
    except (OSError, ValueError):
        return []


def _format_cell(value, delta=None):
    if delta is None or delta == 0:
        return f"{value:,}"
    return f"{value:,} ({signed(delta)})"


def build_13_section_markdown(bundle, pipeline_status, decision, commit_sha, now_utc):
    """Render the complete 13-section MTVM Workshop Growth report pinned to commit_sha."""
    summary = bundle["summary"]
    latest = bundle["latest"]
    combined = bundle.get("combined") or {}
    repack_latest = bundle.get("repack_latest")
    server_latest = bundle.get("server_latest")
    collections = bundle.get("collections") or {}
    candidates = bundle.get("candidates") or {}

    collected_local = local_date(summary["collected_at"], include_seconds=True)
    fresh_until_local = local_date(summary["fresh_until"], include_seconds=True)
    previous = summary["changes"]["previous"]
    net = previous["net"] if previous else {}
    totals = summary["totals"]
    stale_banner = (
        f"> **STALE DATA WARNING:** This Workshop snapshot expired at **{fresh_until_local}** "
        f"(older than 2 hours as of {local_date(utc_stamp(now_utc), True)}).\n\n"
        if bundle.get("direct_stale") else ""
    )

    pack_delta = bundle.get("repack_delta")
    total_delta = net["subscribers"] + pack_delta if pack_delta is not None else None
    prev_conv_delta = None
    if previous and totals.get("conversion_pct") is not None:
        prev_vis = totals["visitors"] - net.get("visitors", 0)
        prev_sub = totals["subscribers"] - net.get("subscribers", 0)
        prev_conv = ratio(prev_sub, prev_vis)
        if prev_conv is not None:
            prev_conv_delta = round(totals["conversion_pct"] - prev_conv, 1)

    lines = [
        "# MTVM Workshop Growth",
        "",
        f"**Collected {collected_local}** · {summary['source']} · Run `{summary.get('collection_run_id') or 'manual'}`",
        "",
        f"Treat direct/repack snapshot as stale after **{fresh_until_local}** (UTC `{summary['fresh_until']}`).",
        f"**Pipeline status** · `{pipeline_status['primary_status']}` — {pipeline_status['dataset_label']}",
        "",
        stale_banner.rstrip() if stale_banner else "",
    ]
    if lines[-1] == "":
        lines.pop()
    lines.extend([
        "",
        "## 1. Overview",
        "",
        f"![Subscription, visitor, favorite, conversion and tracked mod cards]({raw_url(commit_sha, 'reports/overview.svg')})",
        "",
        "| Metric | Current | vs Previous | Scope |",
        "|---|---:|---:|---|",
        f"| Direct subscriptions | {totals['subscribers']:,} | {signed(net['subscribers']) if 'subscribers' in net else '—'} | {summary['count']} original listings |",
        f"| Unique item visitors | {totals['visitors']:,} | {signed(net['visitors']) if 'visitors' in net else '—'} | Sum across items (people may overlap) |",
        f"| Favorites | {totals['favorites']:,} | {signed(net['favorites']) if 'favorites' in net else '—'} | Sum across items |",
        f"| Conversion ratio | {percent(totals['conversion_pct'])} | {signed_decimal(prev_conv_delta, ' pp')} | Subscriptions ÷ cumulative visitors |",
        f"| Confirmed repack subscriptions | {(combined.get('indirect') or {}).get('totals', {}).get('subscribers', 0):,} | {signed(pack_delta) if pack_delta is not None else '—'} | {(combined.get('indirect') or {}).get('listing_count', 0)} verified third-party packs |",
        f"| Combined subscriptions | {(combined.get('deduplicated_combined') or {}).get('totals', {}).get('subscribers', totals['subscribers']):,} | {signed(total_delta) if total_delta is not None else '—'} | {(combined.get('deduplicated_combined') or {}).get('listing_count', summary['count'])} deduplicated IDs |",
        "",
        "## 2. Original mod statistics",
        "",
        f"Sorted by cumulative unique item visitors descending. Deltas compare against "
        f"{local_date(previous['reference_at'], True) if previous else 'no earlier snapshot'}. "
        f"Ratios below `{MIN_VISITORS}` visitors are flagged as small samples.",
        "",
        "| Mod | Visitors | Subscribers | Favorites | Conversion |",
        "|---|---:|---:|---:|---:|",
    ])
    for row in summary["rows"]:
        delta = row.get("delta") or {}
        flags = []
        if row.get("newly_tracked"):
            flags.append("new")
        if row["visitors"] < MIN_VISITORS:
            flags.append(f"<{MIN_VISITORS} visitors")
        suffix = f" · {', '.join(flags)}" if flags else ""
        lines.append(
            f"| [{markdown_clean(row['name'])}](https://steamcommunity.com/sharedfiles/filedetails/?id={row['id']}){suffix} "
            f"| {_format_cell(row['visitors'], delta.get('visitors'))} "
            f"| {_format_cell(row['subscribers'], delta.get('subscribers'))} "
            f"| {_format_cell(row['favorites'], delta.get('favorites'))} "
            f"| {percent(row['conversion_pct'])} |"
        )
    lines.extend([
        f"| **Combined · {summary['count']} mods** | **{_format_cell(totals['visitors'], net.get('visitors'))}** "
        f"| **{_format_cell(totals['subscribers'], net.get('subscribers'))}** "
        f"| **{_format_cell(totals['favorites'], net.get('favorites'))}** | **{percent(totals['conversion_pct'])}** |",
        "",
        "## 3. Conversion bands",
        "",
        f"![Horizontal ratio chart using conversion bands]({raw_url(commit_sha, 'reports/conversion.svg')})",
        "",
        "Bands classify current subscriptions ÷ cumulative unique item visitors (`Green ≥ 40%`, `Blue 30–39.9%`, `Yellow 25–29.9%`, `Red < 25%`).",
        "",
        "| Band | Range | Mods | Sample note |",
        "|---|---|---|---|",
    ])
    bands = summary.get("conversion_bands") or summarize_conversion_bands(summary["rows"])
    for band_name, band_label, _, _ in CONVERSION_BANDS:
        members = bands.get(band_name, {}).get("mods", [])
        mod_list = ", ".join(
            f"{markdown_clean(m['name'])} ({percent(m['conversion_pct'])}{' · <30v' if m['small_sample'] else ''})"
            for m in members
        ) or "None"
        small_count = sum(1 for m in members if m["small_sample"])
        note = f"{small_count} small sample (<{MIN_VISITORS}v)" if small_count else "All ≥30 visitors" if members else "—"
        lines.append(f"| **{band_name}** | {band_label} | {mod_list} | {note} |")

    lines.extend([
        "",
        "## 4. Historical tracker growth",
        "",
        f"![Combined subscriptions, visitors, favorites and individual subscriber history]({raw_url(commit_sha, 'reports/growth.svg')})",
        "",
        f"Comparison baseline for delivery gating: `{decision.get('baseline_source') or 'N/A'}`. "
        f"Tracker windows preserve the **Nov 27, 2026** automated baseline separately from the **Nov 23, 2026** author-supplied baseline.",
        "",
        "| Window | Reference in Newfoundland | Net growth | Existing mods | Opening counts from new mods | Later growth of new mods |",
        "|---|---|---|---|---|---|",
    ])
    for key, title in SHORT_PERIODS:
        change = summary["changes"].get(key)
        if not change:
            lines.append(f"| {title} | Insufficient history | — | — | — | — |")
        else:
            lines.append(
                f"| {title} | {local_date(change['reference_at'])} | {triplet(change['net'], True)} "
                f"| {triplet(change['same_mods'], True)} | {triplet(change['added_first_counts'], True)} "
                f"| {triplet(change['added_later_growth'], True)} |"
            )
    lines.extend([
        "",
        "<details>",
        "<summary>Individual mod comparisons by tracker window</summary>",
        "",
        "| Mod | Previous | 24h | 7d | 30d | Since first tracker snapshot (Nov 27) |",
        "|---|---|---|---|---|---|",
    ])
    for row in summary["rows"]:
        cells = []
        for key, _ in SHORT_PERIODS:
            ch = summary["changes"].get(key)
            if ch and row["id"] in ch["added_ids"]:
                cells.append("New")
            else:
                cells.append(triplet(ch["per_mod"].get(row["id"]) if ch else None, True))
        lines.append(f"| {markdown_clean(row['name'])} | {' | '.join(cells)} |")
    lines.extend(["", "</details>"])

    # Section 5: User-reported Nov 23 author baseline (separate from tracker windows)
    reported_lines = reported_growth_section(summary)
    if reported_lines:
        lines.extend(["", "## 5. Author baseline comparison (Nov 23, 2026)"])
        lines.extend(reported_lines)
    else:
        lines.extend(["", "## 5. Author baseline comparison (Nov 23, 2026)", "", "Author baseline unavailable."])

    # Section 6: Confirmed repacks + separate non-destructive candidate queue notice
    lines.extend(["", "## 6. Confirmed repacks", ""])
    if repack_latest:
        repack_local = local_date(repack_latest["collected_at"], include_seconds=True)
        pack_subs = sum(row["subscribers"] for row in repack_latest["packs"])
        lines.extend([
            f"**Confirmed repacks retrieved** · {repack_local} · **{pack_subs:,} pack subscriptions** across **{len(repack_latest['packs'])} verified packs** "
            f"(strictly separated from direct subscriptions and unverified candidates).",
            "",
            "| Workshop pack | MTVM mods covered | Subscribers | Visitors | Favorites |",
            "|---|---|---:|---:|---:|",
        ])
        id_names = {row["id"]: row["name"] for row in summary["rows"]}
        for pack in sorted(repack_latest["packs"], key=lambda r: (-r["subscribers"], r["id"])):
            covered = ", ".join(id_names.get(oid, oid) for oid in pack["original_ids"])
            lines.append(
                f"| [{markdown_clean(pack['title'])}](https://steamcommunity.com/sharedfiles/filedetails/?id={pack['id']}) "
                f"| {markdown_clean(covered)} | {pack['subscribers']:,} | {pack['visitors']:,} | {pack['favorites']:,} |"
            )
    else:
        lines.append("Confirmed repack snapshot unavailable.")

    cand_rows = candidates.get("candidates", [])
    lines.extend([
        "",
        f"**Candidate audit queue (`data/repack_candidates.json`, excluded from totals):** {len(cand_rows)} tracked candidate(s) — "
        + (", ".join(f"{markdown_clean(c['title'])} [{c['status']}]" for c in cand_rows) if cand_rows else "None") + ".",
    ])

    # Section 7: Independently timestamped servers
    lines.extend(["", "## 7. Server adoption (independently timestamped)", ""])
    if server_latest:
        srv_local = local_date(server_latest["collected_at"], include_seconds=True)
        srv_until = local_date(bundle["server_fresh_until"], include_seconds=True) if bundle.get("server_fresh_until") else "Unavailable"
        srv_metrics = server_latest.get("metrics") or {}
        srv_flag = (
            "STALE (>4h)" if bundle.get("server_stale")
            else "Fresh (<4h · older than Workshop snapshot)" if bundle.get("server_older_than_direct")
            else "Fresh (<4h)"
        )
        lines.extend([
            f"**Server snapshot collected** · {srv_local} · **Fresh until** {srv_until} · Status: **{srv_flag}**",
            "",
            f"![Server adoption]({raw_url(commit_sha, 'reports/server_adoption.svg')})",
            "",
            "| Direct servers | Indirect (repack) servers | Either | Both | Online confirmed | Players | Capacity |",
            "|---:|---:|---:|---:|---:|---:|---:|",
            "| " + " | ".join(
                f"{srv_metrics.get(k):,}" if type(srv_metrics.get(k)) is int else "—"
                for k in ("direct", "indirect", "either", "both", "online_confirmed", "population", "capacity")
            ) + " |",
        ])
    else:
        lines.append("Server inventory snapshot unavailable (4-hour independent freshness window).")

    # Section 8: Collection adoption (Tracker D)
    lines.extend(["", "## 8. Collection adoption (Tracker D)", ""])
    col_rows = collections.get("collections", [])
    col_status = (collections.get("provider_status") or {}).get("status", "unknown")
    col_when = local_date(collections["collected_at"], True) if collections.get("collected_at") else "Pending sync"
    lines.append(
        f"**Collections retrieved** · {col_when} · Provider status: `{col_status}` "
        f"(tracked separately from repacks and subscription totals)."
    )
    lines.append("")
    if col_rows:
        lines.extend([
            "| Collection | Status / Source | Items | Matched MTVM mods |",
            "|---|---|---:|---|",
        ])
        for col in col_rows:
            matched = ", ".join(col.get("matched_original_names") or col.get("matched_original_ids") or []) or "Pending / none matched"
            lines.append(
                f"| [{markdown_clean(col['title'])}](https://steamcommunity.com/sharedfiles/filedetails/?id={col['id']}) "
                f"| {col.get('discovery_source', 'seed')} | {col.get('item_count', 0):,} | {markdown_clean(matched)} |"
            )
    else:
        lines.append("No third-party collections recorded yet.")

    # Section 9: Release & update benchmarks
    lines.extend([
        "",
        "## 9. Release and update timeline & benchmarks",
        "",
        "| Mod | Event | Newfoundland date and time | Evidence |",
        "|---|---|---|---|",
    ])
    timeline = []
    for event in summary.get("events", []):
        at = local_date(event["at"]) if event.get("at") else "Unverified"
        day = timestamp(event["at"] or event["previous_at"]).astimezone(LOCAL).date()
        timeline.append((day, f"| {markdown_clean(event['name'])} | {event['type']} · {markdown_clean(event['label'])} | {at} | {event['timing']} |"))
    for event in (summary.get("reported_history") or {}).get("events", []):
        day = timestamp(event["date"] + "T00:00:00+00:00").date()
        timeline.append((day, f"| Portfolio | {markdown_clean(event['label'])} | {day:%b %d, %Y} | User-reported date |"))
    lines.extend(row for _, row in sorted(timeline, key=lambda entry: entry[0], reverse=True))
    lines.extend([
        "",
        "| Mod and update | Pre-update snapshot | Since baseline | 24h | 48h | 72h | 7d | 30d |",
        "|---|---|---|---|---|---|---|---|",
    ])
    for event in summary.get("events", []):
        if event.get("type") == "Release":
            continue
        baseline = local_date(event["previous_at"], True) if event.get("baseline") else "Unavailable"
        windows = [checkpoint_text(event["windows"].get(key), triplet((event["windows"].get(key) or {}).get("delta"), True))
                   for key in AFTER_UPDATE]
        lines.append(
            f"| {markdown_clean(event['name'])} · {markdown_clean(event['label'])} | {baseline} "
            f"| {triplet(event.get('latest_delta'), True)} | {' | '.join(windows)} |"
        )

    lines.extend(["", "### Checkpoint observations", "",
                  "| Event | Target | Nearest before | At or after |",
                  "|---|---|---|---|"])
    for event in summary.get("events", []):
        for period, window in event.get("checkpoints", {}).items():
            if timestamp(window["target"]) > timestamp(summary["collected_at"]):
                continue
            cells = []
            for point in (window["before"], window["at_or_after"]):
                cells.append(f"{local_date(point['at'], True)} · {triplet(point['value'])}" if point else "—")
            lines.append(f"| {markdown_clean(event['name'])} · {event['type']} · {local_date(event['at'])} "
                         f"| {period} · {local_date(window['target'], True)} | {' | '.join(cells)} |")

    # Section 10: Milestones
    goals = summary["milestones"]
    target = goals.get("next_portfolio_target")
    lines.extend([
        "",
        "## 10. Milestones",
        "",
        f"![Progress bars for subscriber milestones]({raw_url(commit_sha, 'reports/milestones.svg')})",
        "",
        f"- Closest to **100** individual subscribers: **{markdown_clean(goals['leader'])}** at **{goals['individual']['current']:,}** ({goals['individual']['remaining']:,} to go).",
        f"- Next direct portfolio target: **{target:,} direct** subscriptions." if target else "- All configured portfolio milestones reached.",
    ])
    for goal in goals["portfolio"]:
        reached = f"First observed {local_date(goal['first_observed_at'])}" if goal["first_observed_at"] else f"{goal['remaining']:,} to go"
        lines.append(f"  - Portfolio **{goal['target']:,}**: {goal['current']:,} / {goal['target']:,} ({percent(goal['percent'])}) · {reached}")

    # Section 11: Performance highlights
    lines.extend(["", "## 11. Performance highlights", ""])
    highlights = summary["highlights"]
    highlight_labels = (
        ("subscriber_gains", "Biggest subscriber gains"),
        ("visitor_gains", "Biggest visitor gains"),
        ("subscriber_losses", "Subscriber losses"),
        ("peaks", "New all-time subscriber peaks"),
        ("top_ratios", "Highest ratios on 30+ visitors"),
        ("low_ratios", "Below 25% on 30+ visitors"),
        ("small_samples", f"Small samples (<{MIN_VISITORS} visitors)"),
    )
    for key, title in highlight_labels:
        entries = []
        for name, amount in highlights.get(key, []):
            val = percent(amount) if key.endswith("ratios") else f"{amount:,} visitors" if key == "small_samples" else f"{amount:,}" if key == "peaks" else signed(amount)
            entries.append(f"{markdown_clean(name)} {val}")
        lines.append(f"- **{title}** · {', '.join(entries) if entries else 'None in latest collection'}.")

    # Section 12: Coverage & verification status
    lines.extend([
        "",
        "## 12. Coverage & verification status",
        "",
        f"- **Identity & scope verified**: SteamID64 `{latest['creator_steamid']}`, DayZ AppID `{latest['app_id']}`, unique IDs (`{summary['count']}` direct + `{len((repack_latest or {}).get('packs', []))}` repacks), row sums verified (`{bundle['valid']}`).",
        f"- **Run classification**: `{pipeline_status['primary_status']}` (`workflow={pipeline_status['workflow_status']}`, `dataset={pipeline_status['dataset_status']}`). Detail: {pipeline_status['workflow_detail']}.",
        f"- **Delivery rule evaluation**: mode=`{decision['mode']}`, send=`{decision['send']}`, reason=`{decision['reason']}`, baseline=`{decision.get('baseline_source')}`.",
        f"- **Candidate queue (`repack_candidates.json`) provider**: `{(candidates.get('provider_status') or {}).get('status', 'untracked')}` ({len(cand_rows)} candidates, excluded from totals).",
        f"- **Collection tracker (`collections.json`) provider**: `{col_status}` ({len(col_rows)} tracked collections, excluded from totals).",
        "",
        "## 13. Pinned snapshot & report links",
        "",
        f"- [Full Growth Report (`reports/growth_details.md`)]({blob_url(commit_sha, 'reports/growth_details.md')})",
        f"- [Combined Portfolio (`reports/combined.md`)]({blob_url(commit_sha, 'reports/combined.md')})",
        f"- [Confirmed Repacks (`reports/repacks.md`)]({blob_url(commit_sha, 'reports/repacks.md')})",
        f"- [Server Adoption (`reports/servers.md`)]({blob_url(commit_sha, 'reports/servers.md')})",
        f"- Commit-pinned charts (`{commit_sha[:12] if commit_sha != 'main' else 'main'}`): "
        f"[overview.svg]({raw_url(commit_sha, 'reports/overview.svg')}) · "
        f"[conversion.svg]({raw_url(commit_sha, 'reports/conversion.svg')}) · "
        f"[growth.svg]({raw_url(commit_sha, 'reports/growth.svg')}) · "
        f"[milestones.svg]({raw_url(commit_sha, 'reports/milestones.svg')})",
        "",
    ])
    if repack_latest and repack_latest.get("unavailable"):
        from .collect_repacks import coverage_notice
        lines[1:1] = ["", coverage_notice(repack_latest), ""]
    return "\n".join(lines)


def build_discord_payload(bundle, pipeline_status, decision, commit_sha):
    """Build compact Discord webhook embed summarizing verified changes and pinned links."""
    summary = bundle["summary"]
    combined = bundle.get("combined") or {}
    totals = summary["totals"]
    comp = decision.get("comparison")
    net = comp["net"] if comp else (summary["changes"]["previous"]["net"] if summary["changes"]["previous"] else {})
    stale_prefix = "[STALE] " if bundle.get("direct_stale") else ""
    title = f"{stale_prefix}MTVM Workshop Growth · {local_date(summary['collected_at'], True)}"
    pack_subs = (combined.get("indirect") or {}).get("totals", {}).get("subscribers", 0)
    srv = bundle.get("server_latest") or {}
    srv_metrics = srv.get("metrics") or {}
    cols = bundle.get("collections") or {}
    goals = summary["milestones"]

    lines = [
        f"**Direct:** {totals['subscribers']:,} subs ({signed(net.get('subscribers', 0))}) · "
        f"{totals['visitors']:,} visitors ({signed(net.get('visitors', 0))}) · "
        f"{totals['favorites']:,} favs ({signed(net.get('favorites', 0))}) · **{percent(totals['conversion_pct'])}**",
        f"**Confirmed Repacks:** {pack_subs:,} subs · **Leader:** {goals['leader']} ({goals['individual']['current']:,}/100) · "
        f"**Next target:** {goals.get('next_portfolio_target') or 'All reached'}",
    ]
    if combined.get("indirect", {}).get("unavailable"):
        lines.append("Partial repack coverage. Unavailable listings excluded.")
    if srv_metrics:
        lines.append(
            f"**Servers ({'stale' if bundle.get('server_stale') else 'fresh <4h'}):** "
            f"{srv_metrics.get('either', 0)} total ({srv_metrics.get('direct', 0)} direct, {srv_metrics.get('indirect', 0)} indirect)"
        )
    if cols.get("collections"):
        lines.append(
            f"**Collections (Tracker D):** {cols.get('totals', {}).get('verified_mtvm_collections', len(cols['collections']))} matched"
        )
    triggers = ", ".join(decision.get("triggers") or [decision["reason"]])
    lines.extend([
        f"**Comparison:** `{decision.get('baseline_source')}` · **Triggers:** `{triggers}`",
        f"**Status:** `{pipeline_status['primary_status']}` · [Full Report]({blob_url(commit_sha, 'REPORT.md')}) · [Charts]({blob_url(commit_sha, 'reports/growth_details.md')})",
    ])
    return {
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                "title": title[:256],
                "url": blob_url(commit_sha, "REPORT.md"),
                "description": "\n".join(lines)[:4096],
                "image": {"url": raw_url(commit_sha, "reports/overview.svg")},
            }
        ],
    }


def send_discord_webhook(webhook_url, payload):
    """POST Discord notification from GitHub Secret; never leaks secret and handles errors cleanly."""
    if not webhook_url or not webhook_url.strip():
        return {"outcome": "webhook_missing", "detail": "DISCORD_WEBHOOK_URL secret is not configured"}
    request = Request(
        webhook_url.strip(),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "MTVM-Workshop-Tracker/1.1"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            return {"outcome": "sent", "http_status": response.status}
    except HTTPError as error:
        return {"outcome": "failed", "detail": f"Discord HTTP {error.code}"}
    except (OSError, ValueError) as error:
        return {"outcome": "failed", "detail": f"Discord request error: {error}"}


def record_delivery_outcome(state, bundle, decision, outcome_info, mode, now_utc):
    """Update persistent delivery_state structure with bounded attempt history."""
    latest = bundle["latest"]
    repack_latest = bundle.get("repack_latest") or {}
    srv = bundle.get("server_latest") or {}
    cols = bundle.get("collections") or {}
    entry = {
        "evaluated_at": utc_stamp(now_utc),
        "mode": mode,
        "scheduled_slot_id": decision.get("slot_id"),
        "snapshot_collected_at": latest.get("collected_at"),
        "collection_run_id": latest.get("collection_run_id"),
        "reason": decision.get("reason"),
        "triggers": decision.get("triggers", []),
        "outcome": outcome_info["outcome"],
        "detail": outcome_info.get("detail"),
    }
    history = [*state.get("history", []), entry][-30:]
    state["history"] = history
    if outcome_info["outcome"] == "sent":
        state["last_delivered"] = {
            "delivered_at": utc_stamp(now_utc),
            "mode": mode,
            "scheduled_slot_id": decision.get("slot_id"),
            "collected_at": latest.get("collected_at"),
            "collection_run_id": latest.get("collection_run_id"),
            "collection_slot": latest.get("collection_slot"),
            "totals": latest.get("totals"),
            "items_by_id": {row["id"]: row for row in latest.get("items", [])},
            "confirmed_repack_ids": sorted(row["id"] for row in repack_latest.get("packs", [])),
            "server_collected_at": srv.get("collected_at"),
            "server_either": (srv.get("metrics") or {}).get("either"),
            "collection_adoption_ids": sorted(row["id"] for row in cols.get("collections", []) if row.get("matched_original_ids")),
            "outcome": "sent",
        }
    return state


def run_pipeline(
    root,
    *,
    mode="auto",
    render_only=False,
    notify_only=False,
    dry_run=False,
    commit_sha=None,
    now_utc=None,
    webhook_url=None,
    workflow_runs=None,
):
    """Execute verified report generation, gating check, optional webhook delivery, and state update."""
    root = Path(root)
    now_utc = now_utc or datetime.now(timezone.utc)
    resolved_sha = resolve_commit_sha(commit_sha)
    bundle = verify_snapshot_bundle(root, now_utc)
    state_path = root / "data" / "delivery_state.json"
    state = load_delivery_state(state_path)

    if workflow_runs is None:
        workflow_runs = fetch_workflow_runs(os.environ.get("GITHUB_TOKEN"))
    pipeline_status = classify_run_status(
        bundle, now_utc, workflow_runs=workflow_runs, delivery_state=state,
        current_run_id=os.environ.get("GITHUB_RUN_ID"),
    )
    decision = evaluate_notification(bundle, state, mode, now_utc)

    if not bundle["valid"]:
        report_text = "# MTVM Workshop Growth\n\n**Verification failed — notifications suppressed.**\n\n" + "\n".join(
            f"- {err}" for err in bundle["errors"]
        ) + "\n"
        result = {"valid": False, "errors": bundle["errors"], "decision": decision, "pipeline_status": pipeline_status, "outcome": {"outcome": "blocked_invalid"}}
        if not dry_run:
            save_delivery_state(state_path, state)
            (root / "data" / "pipeline_status.json").write_text(json.dumps(pipeline_status, indent=2) + "\n", encoding="utf-8", newline="\n")
        return result, report_text, None

    link_ref = "main" if render_only and not commit_sha else resolved_sha
    detailed = build_13_section_markdown(bundle, pipeline_status, decision, link_ref, now_utc)
    report_text = compact_report.build(root, bundle, pipeline_status, now_utc, REPO, link_ref, workflow_runs)
    payload = build_discord_payload(bundle, pipeline_status, decision, resolved_sha)

    if render_only and not notify_only:
        outcome_info = {"outcome": "rendered_only", "detail": decision["reason"]}
    elif dry_run:
        outcome_info = {"outcome": "dry_run_would_send" if decision["send"] else "dry_run_suppressed", "detail": decision["reason"]}
    elif decision["send"]:
        outcome_info = send_discord_webhook(webhook_url if webhook_url is not None else os.environ.get("DISCORD_WEBHOOK_URL"), payload)
        if outcome_info["outcome"] == "sent" and mode in {"manual", "full_report", "report_only"}:
            outcome_info["detail"] = "manual_sent"
    else:
        outcome_info = {"outcome": "suppressed", "detail": decision["reason"]}

    if not dry_run:
        (root / "REPORT.md").write_text(report_text, encoding="utf-8", newline="\n")
        (root / "reports/latest.md").write_text(report_text, encoding="utf8", newline="\n")
        (root / "reports/detailed.md").write_text(detailed, encoding="utf8", newline="\n")
        (root / "data" / "pipeline_status.json").write_text(
            json.dumps({**pipeline_status, "checked_at": utc_stamp(now_utc), "decision": {k: v for k, v in decision.items() if k != "comparison"}}, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        if not render_only or notify_only:
            updated_state = record_delivery_outcome(state, bundle, decision, outcome_info, mode, now_utc)
            save_delivery_state(state_path, updated_state)
        step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if step_summary and not notify_only:
            with open(step_summary, "a", encoding="utf-8", newline="\n") as out:
                out.write(report_text)

    return {
        "valid": True,
        "commit_sha": resolved_sha,
        "pipeline_status": pipeline_status,
        "decision": {k: v for k, v in decision.items() if k != "comparison"},
        "outcome": outcome_info,
    }, report_text, payload


def main():
    parser = argparse.ArgumentParser(description="Verify, render, and deliver MTVM Workshop Growth report")
    parser.add_argument("--mode", default="auto", choices=("auto", "full_report", "collect_only", "report_only", "manual", "scheduled"))
    parser.add_argument("--render-only", action="store_true")
    parser.add_argument("--notify-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--commit-sha", default=None)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    normalized_mode = "scheduled" if args.mode == "auto" else args.mode
    result, _, _ = run_pipeline(
        root,
        mode=normalized_mode,
        render_only=args.render_only,
        notify_only=args.notify_only,
        dry_run=args.dry_run,
        commit_sha=args.commit_sha,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["valid"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
