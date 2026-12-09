"""Short portfolio report shared by GitHub and the repository."""
import os
from datetime import timedelta

from .collect_workshop import timestamp, ratio
from .public_workshop import read, safe
from .render_workshop import local_date, percent
from .workshop_report_data import PERIODS


def elapsed(seconds):
    return str(timedelta(seconds=round(seconds)))


def value(current, delta):
    return f"{current:,} ({delta:+,})" if delta is not None else f"{current:,} (—)"


def visibility(root, name, now, run_id):
    path = root / "data" / name
    try:
        snapshot = read(path / "latest.json", {})
        attempt = read(path / "attempt.json", {})
        age = elapsed((now - timestamp(snapshot["collected_at"])).total_seconds()) if snapshot else "no snapshot"
        freshness = "stale" if snapshot and now > timestamp(snapshot["fresh_until"]) else ""
        errors = attempt.get("errors", [])
        detail = safe(errors[0])[:140] if errors else ""
        status = f"{attempt.get('status', 'pending')} {freshness} · {age} · {detail}".rstrip(" ·")
        current = (snapshot and snapshot.get("run_id") == os.getenv("GITHUB_RUN_ID", run_id) and not freshness
                   and attempt.get("status") in ("ok", "partial"))
        if name == "rankings":
            events = []
            for row in snapshot.get("observations", []) if current else []:
                if row["rank"] and (row["rank"] != row["previous_rank"] or row["new_milestones"]):
                    milestones = ", ".join(row["new_milestones"])
                    if row.get("retrieval") == "cached":
                        milestones += " (cached)"
                    events.append(f"- {safe(row['title'])} · {safe(row['category'])} · {row['sort']} · "
                                  f"{row['previous_rank'] or '—'} → #{row['rank']} {milestones}")
        else:
            events = []
            for row in snapshot.get("changes", []) if current else []:
                label = safe(snapshot["items"][row["workshop_id"]]["title"])
                question = " · possibly unanswered" if row["possible_unanswered"] else ""
                events.append(f"- [{label}]({row['source_url']}) · {row['change']} {row['classification']}"
                              f"{question} · {safe(row['text'][:125])}")
        return status, events, snapshot.get("items", {})
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return "unavailable · unreadable optional data", [], {}


def build(root, bundle, status, now, repo, sha, runs):
    summary, combined = bundle["summary"], bundle["combined"]
    latest = bundle["latest"]
    run_id = latest["collection_run_id"]
    run = next((r for r in runs if str(r.get("id")) == str(run_id)), {})
    number = run.get("run_number") or (os.getenv("GITHUB_RUN_NUMBER") if os.getenv("GITHUB_RUN_ID") == run_id else None)
    previous = summary["changes"]["previous"]
    net = previous["net"] if previous else {}
    totals = summary["totals"]
    packs = bundle["repack_latest"]["packs"]
    indirect = combined["indirect"]["totals"]["subscribers"]
    pack_delta = bundle.get("repack_delta")
    total_delta = net["subscribers"] + pack_delta if pack_delta is not None else None
    conversion = percent(totals["conversion_pct"])
    if previous:
        prior_ratio = ratio(totals["subscribers"] - net["subscribers"], totals["visitors"] - net["visitors"])
        if prior_ratio is not None and totals["conversion_pct"] is not None:
            conversion += f" ({totals['conversion_pct'] - prior_ratio:+.1f} pp)"
    stamp = local_date(summary["collected_at"], True)
    url = f"https://github.com/{repo}"
    freshness = "STALE DATA WARNING" if bundle["direct_stale"] else "Fresh"
    lines = ["# MTVM Workshop", "",
             f"**{stamp}** · [Run #{number or run_id}]({url}/actions/runs/{run_id}) · "
             f"{latest.get('collection_trigger', 'unknown')} · **{freshness}** · Validated",
             "", "| Direct | Repack | Combined | Item visitors | Favorites | Conversion |",
             "|---:|---:|---:|---:|---:|---:|",
             f"| {value(totals['subscribers'], net.get('subscribers'))} | {value(indirect, pack_delta)} "
             f"| {value(totals['subscribers'] + indirect, total_delta)} | {value(totals['visitors'], net.get('visitors'))} "
             f"| {value(totals['favorites'], net.get('favorites'))} | {conversion} |", "",
             f"{summary['count']} originals · {len(packs)} packs · Changes since "
             f"{local_date(previous['reference_at'], True) if previous else 'first observation'}. "
             "People can overlap across listings. Conversion divides current direct subscriptions by cumulative item visitors.",
             "", "## 1. Portfolio", "", "| Mod | Visitors (Δ) | Subscribers (Δ) | Favorites (Δ) | Conversion | Indirect |",
             "|---|---:|---:|---:|---:|---:|"]
    if bundle["repack_latest"].get("unavailable"):
        from .collect_repacks import coverage_notice
        lines[3:3] = ["", coverage_notice(bundle["repack_latest"])]
    for row in sorted(summary["rows"], key=lambda r: -r["visitors"]):
        fields = [value(row[k], (row["delta"] or {}).get(k)) for k in ("visitors", "subscribers", "favorites")]
        reach = sum(p["subscribers"] for p in packs if row["id"] in p["original_ids"])
        link = f"[{safe(row['name'])}](https://steamcommunity.com/sharedfiles/filedetails/?id={row['id']})"
        lines.append(f"| {link} | {' | '.join(fields)} | {percent(row['conversion_pct'])} | {reach} |")
    lines.extend(["", "Indirect counts can overlap across mods. Each pack contributes once to combined subscriptions.",
                  "", "## 2. Historical growth", "",
                  f"![Workshop growth](https://raw.githubusercontent.com/{repo}/{sha}/reports/growth.svg)", "",
                  "| Period | Actual elapsed | Subs | Established | New releases | Visitors | Favorites |",
                  "|---|---|---:|---:|---:|---:|---:|"])
    for key in ("previous", *PERIODS, "all_time"):
        strict = summary["changes"].get(key)
        comparison = strict or summary.get("nearest", {}).get(key)
        if not comparison:
            continue
        label = {"previous": "Previous", "all_time": "Tracker lifetime"}.get(key, key)
        if not strict:
            label += " · nearest"
        diff = comparison["net"]
        existing = comparison["same_mods"]["subscribers"]
        added = comparison["added_first_counts"]["subscribers"] + comparison["added_later_growth"]["subscribers"]
        interval = timestamp(summary["collected_at"]) - timestamp(comparison["reference_at"])
        lines.append(f"| {label} | {elapsed(interval.total_seconds())} | {diff['subscribers']:+} | {existing:+} "
                     f"| {added:+} | {diff['visitors']:+} | {diff['favorites']:+} |")
    author = (summary.get("reported_history") or {}).get("comparison")
    if author:
        growth = author.get("subscriber_growth") or {}
        diff = author["net"]
        ref = author["reference"]
        lines.append(f"| Author baseline | {ref['date']} {ref.get('period', '')} | {diff['subscribers']:+} "
                     f"| {growth.get('existing_mods', '—')} | {growth.get('new_releases', '—')} "
                     f"| {diff['visitors']:+} | {diff['favorites']:+} |")
    lines.extend(["", "## 3. Releases, updates and visibility", ""])
    updates = []
    since = timestamp(previous["reference_at"]) if previous else timestamp(summary["collected_at"])
    for event in summary["events"]:
        if not event["at"]:
            continue
        if timestamp(event["at"]) > since:
            updates.append(f"- {safe(event['name'])} · {event['type']} · {local_date(event['at'], True)} · {event['timing']}")
        for label, checkpoint in event.get("checkpoints", {}).items():
            point = checkpoint["at_or_after"]
            if point and timestamp(point["at"]) > since:
                offset = point["offset_seconds"]
                delay = f" · {elapsed(offset)} late" if offset else ""
                count = value(point["value"]["subscribers"], (point["delta"] or {}).get("subscribers"))
                updates.append(f"- {safe(event['name'])} · {event['type']} {local_date(event['at'])} · {label}{delay} · {count} subs")
    owned = {}
    health = {}
    for name in ("rankings", "comments"):
        health[name], events, items = visibility(root, name, now, run_id)
        updates.extend(events)
        owned.update({k: v for k, v in items.items() if v.get("collection")})
    lines.extend(updates or ["No new verified events this collection."])
    lines.extend(["", "## 4. Distribution and adoption", "", "| Confirmed pack | Original mods | Subs |",
                  "|---|---:|---:|"])
    for row in sorted(packs, key=lambda r: -r["subscribers"]):
        lines.append(f"| [{safe(row['title'])}](https://steamcommunity.com/sharedfiles/filedetails/?id={row['id']}) "
                     f"| {len(row['original_ids'])} | {row['subscribers']} |")
    cols = (bundle["collections"] or {}).get("collections", [])
    names = [safe(row["title"]) for row in cols if not row.get("own_creator")]
    names.extend(safe(row["title"]) for row in owned.values())
    lines.extend(["", f"{len((bundle['candidates'] or {}).get('candidates', []))} unconfirmed candidates excluded · "
                  f"Collections · {', '.join(names) or 'no verified records'}", ""])
    server = bundle.get("server_latest") or {}
    if server:
        m = server["metrics"]
        lines.append(f"**{m['either']} known servers** · {m['direct']} direct · {m['indirect']} indirect · "
                     f"{m.get('matched_in_this_collection', '—')} matched in scan · {m.get('last_known_only', '—')} historical. "
                     f"Reported population {m['population']} / {m['capacity']}. Coverage is partial.")
        if server.get("collection_run_id") == run_id:
            new = server.get("changes", {}).get("new_servers", [])
            if new:
                lines.append("New servers · " + ", ".join(safe(s.get("name") or s["key"]) for s in server["servers"] if s["key"] in new))
            delta = server.get("changes", {}).get("population_changes", [])
            if delta:
                lines.append(f"Population across {len(delta)} changed servers · {sum(s['after']-s['before'] for s in delta):+}")
    lines.extend(["", "## 5. Milestones and tracker health", ""])
    goals = summary["milestones"]
    for goal in [goals["individual"], *goals["portfolio"]]:
        reached = goal["first_observed_at"]
        new = reached and timestamp(reached) > since
        if goal["target"] == 300 and not new:
            continue
        title = goals["leader"] if goal is goals["individual"] else "Direct"
        lines.append(f"- {safe(title)} · {goal['current']}/{goal['target']} · {goal['percent']}% · "
                     f"{goal['remaining']} remaining" + (f" · reached {local_date(reached)}" if new else ""))
    last = next((r for r in runs if r.get("status") == "completed"), None)
    lines.extend(["", f"Workflow · {status['workflow_status']} at render time" +
                  (f" · Last completed #{last.get('run_number', last['id'])} {last.get('conclusion')}" if last else ""),
                  "", f"- Workshop expires {local_date(bundle['direct_fresh_until'], True)}",
                  f"- Server scan · {local_date(server['collected_at'], True) if server else 'unavailable'} · "
                  f"{'stale or unavailable' if bundle['server_stale'] else 'fresh'}"])
    for provider, record in ((bundle.get("server_summary") or {}).get("latest_attempt_sources") or server.get("sources", {})).items():
        reason = record.get("reason") or next(iter(record.get("errors", [])), "")
        lines.append(f"- {safe(provider)} · {record['status']} {safe(reason)[:100]}")
    for key in ("candidates", "collections"):
        record = (bundle[key] or {}).get("provider_status", {})
        last_check = record.get("attempt_at") or record.get("checked_at")
        when = f" · {local_date(last_check, True)}" if last_check else ""
        lines.append(f"- {key.title()} · {record.get('status', 'unknown')}{when} {safe(next(iter(record.get('errors', [])), ''))[:100]}")
    lines.extend(f"- {safe(warning)}" for warning in bundle.get("warnings", []))
    for name, info in health.items():
        lines.append(f"- {name.title()} · {info}".rstrip())
    lines.extend(["", f"[Detailed report]({url}/blob/{sha}/reports/detailed.md) · "
                  f"[Full history and charts]({url}/blob/{sha}/reports/growth_details.md) · "
                  f"[Reports directory]({url}/tree/{sha}/reports)", ""])
    return "\n".join(line.rstrip() for line in lines)
