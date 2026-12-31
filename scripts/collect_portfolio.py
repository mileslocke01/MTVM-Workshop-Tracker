"""Collect and publish one verified pair of direct and repack observations."""
import json
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import collect_repacks as repacks
from . import collect_workshop as workshop
from .render_workshop import render_reports
from .render_servers import portfolio_markdown, portfolio_section
from .workshop_report_data import FRESH_FOR, LOCAL


def now_utc():
    return datetime.now(timezone.utc)


def fetch_with_receipts(item_ids):
    ids = sorted(item_ids)
    width = workshop.DETAILS_BATCH_SIZE
    batches = [ids[start:start + width] for start in range(0, len(ids), width)]

    def fetch(batch):
        details = workshop.fetch_details(batch)
        received = now_utc()
        if details.keys() != set(batch):
            raise ValueError("Steam returned mismatched Workshop batch IDs")
        return details, received

    if len(batches) == 1:
        results = [fetch(batches[0])]
    else:
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(fetch, batches))

    details, receipts = {}, {}
    for batch, received in results:
        details.update(batch)
        receipts.update(dict.fromkeys(batch, received))
    return details, receipts


def by_id(rows):
    unique = {}
    for row in rows:
        item_id = row["id"]
        if not workshop.valid_id(item_id) or item_id in unique:
            raise ValueError(f"Invalid or duplicate Workshop listing ID {item_id}")
        unique[item_id] = row
    return unique


def combined_summary(direct, indirect):
    for key in ("collection_slot", "collection_run_id"):
        if not direct[key] or direct[key] != indirect[key]:
            raise ValueError(f"Original and repack observations disagree on {key}")
    originals = by_id(direct["items"])
    packs = by_id(indirect["packs"])
    if originals.keys() & packs.keys():
        raise ValueError("An original Workshop ID also appears as a repack")
    pack_ids_by_mod = {item_id: [] for item_id in originals}
    for pack_id, pack in packs.items():
        original_ids = pack["original_ids"]
        if not original_ids or len(original_ids) != len(set(original_ids)):
            raise ValueError(f"Invalid original mapping for repack {pack_id}")
        for item_id in original_ids:
            if item_id not in pack_ids_by_mod:
                raise ValueError(f"Unverified original ID {item_id} in repack {pack_id}")
            pack_ids_by_mod[item_id].append(pack_id)

    source_info = {}
    for key, snapshot, listings in (
        ("direct", direct, originals),
        ("indirect", indirect, packs),
    ):
        source_info[key] = {
            "collected_at": snapshot["collected_at"],
            "collected_at_local": snapshot["collected_at_local"],
            "listing_count": len(listings),
            "totals": workshop.sums(listings.values()),
        }
    if any(source_info["direct"]["totals"][key] != direct["totals"][key] for key in workshop.COUNTS):
        raise ValueError("Original totals disagree with the verified rows")
    listing_union = originals | packs
    earliest = min(workshop.timestamp(s["collected_at"]) for s in source_info.values())
    return {
        "collection_run_id": direct["collection_run_id"],
        "collection_slot": direct["collection_slot"],
        "collection_trigger": direct["collection_trigger"],
        "reporting_timezone": workshop.TIMEZONE,
        "fresh_until": workshop.utc_stamp(earliest + FRESH_FOR),
        **source_info,
        "deduplicated_combined": {
            "deduplication_key": "workshop_listing_id",
            "listing_count": len(listing_union),
            "totals": workshop.sums(listing_union.values()),
            "unique_people": None,
            "server_installations": None,
        },
        "mods": [
            {
                "id": item_id,
                "name": row["name"],
                "direct_subscribers": row["subscribers"],
                "confirmed_pack_ids": sorted(pack_ids_by_mod[item_id]),
                "indirect_subscribers": sum(packs[key]["subscribers"] for key in pack_ids_by_mod[item_id]),
            }
            for item_id, row in originals.items()
        ],
    }


def combined_report(summary, direct, indirect):
    groups = (
        ("Original listings", summary["direct"]),
        ("Confirmed repacks", summary["indirect"]),
        ("All unique listings", summary["deduplicated_combined"]),
    )
    lines = [
        "# MTVM Workshop portfolio",
        "",
        f"**Originals retrieved** · {repacks.label(direct)}",
        "",
        f"**Repacks retrieved** · {repacks.label(indirect)}",
        "",
        f"Treat this report as stale after {repacks.label({'collected_at': summary['fresh_until']})}.",
        "",
        "| Scope | Listings | Subscriptions | Item visitors | Favorites |",
        "|---|---:|---:|---:|---:|",
    ]
    if indirect.get("unavailable"):
        lines[2:2] = [repacks.coverage_notice(indirect), ""]
    for title, section in groups:
        totals = section["totals"]
        lines.append(f"| {title} | {section['listing_count']:,} | {totals['subscribers']:,} | "
                     f"{totals['visitors']:,} | {totals['favorites']:,} |")
    lines.extend([
        "",
        "Each Workshop listing contributes once to the portfolio totals. People can subscribe to more than one listing. "
        "A pack contributes to every original mod it contains.",
        "",
        "| Original mod | Direct subscriptions | Confirmed packs | Pack subscriptions |",
        "|---|---:|---:|---:|",
    ])
    for row in summary["mods"]:
        title = repacks.title_cell(row["name"], row["id"])
        lines.append(f"| {title} | {row['direct_subscribers']:,} | {len(row['confirmed_pack_ids']):,} | "
                     f"{row['indirect_subscribers']:,} |")
    lines.extend([
        "",
        "[Original growth and charts](latest.md) · [Repack details](repacks.md) · [Summary JSON](combined.json)",
        "",
        portfolio_markdown(summary["server_adoption"]),
    ])
    return "\n".join(lines)


def write_pair(root, direct, indirect, previous_repack, registered, summary):
    # Generate every output in isolation. GitHub publishes the completed set in one commit.
    with TemporaryDirectory(prefix=".workshop-collection-", dir=root) as directory:
        staged = Path(directory)
        data, reports = staged / "data", staged / "reports"
        shutil.copytree(root / "data", data)
        workshop.save_snapshot(data, direct)
        log = data / "repack_history.jsonl"
        with log.open("a+b") as history:
            if history.seek(0, os.SEEK_END):
                history.seek(-1, os.SEEK_END)
                if history.read(1) != b"\n":
                    history.write(b"\n")
            history.write(json.dumps(indirect, separators=(",", ":")).encode("utf-8") + b"\n")

        render_reports(data, reports)
        generated = {
            "repacks.md": repacks.render(indirect, previous_repack, direct, registered, None),
            "combined.md": combined_report(summary, direct, indirect),
            "combined.json": json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        }
        for name, content in generated.items():
            (reports / name).write_text(content, encoding="utf-8", newline="\n")

        (root / "reports").mkdir(exist_ok=True)
        for path in [data / "latest.json", data / "history.jsonl", log, *reports.iterdir()]:
            path.replace(root / path.relative_to(staged))


def unavailable_reason(item_id, row):
    # Only explicit Steam listing-level responses qualify. Never ignore a
    # malformed batch, transport failure, changed app, or unexpected owner.
    if str(row.get("publishedfileid")) != item_id or type(row.get("result")) is not int:
        return None
    if row["result"] in (9, 15):
        return "Steam result " + str(row["result"])
    if (row["result"] == 1 and str(row.get("consumer_app_id", workshop.APP_ID)) == str(workshop.APP_ID)
            and str(row.get("creator", "")) != workshop.CREATOR):
        if row.get("banned") is True:
            return "banned"
        if type(row.get("visibility")) is int and row["visibility"] in (1, 2, 3):
            return "non-public"
    return None


def checked_repacks(registered, details, receipts):
    retry = {key: unavailable_reason(key, details[key]) for key in registered}
    retry = {key: reason for key, reason in retry.items() if reason}
    excluded = {}
    if retry:
        second, times = fetch_with_receipts(retry)
        for key, reason in retry.items():
            if unavailable_reason(key, second[key]) == reason:
                excluded[key] = {"reason": reason, "first_check": workshop.utc_stamp(receipts[key]),
                                 "confirmed_at": workshop.utc_stamp(times[key])}
            details[key], receipts[key] = second[key], times[key]
    active = {key: registered[key] for key in sorted(registered) if key not in excluded}
    if registered and not active:
        raise ValueError("No confirmed repack could be measured")
    rows = repacks.validate_packs({key: details[key] for key in active}, active)
    return rows, excluded


def six_hour_slot(when):
    # Early scheduled collections belong to the upcoming nominal six-hour slot.
    local = when.astimezone(LOCAL) + timedelta(minutes=12)
    boundary = local.replace(hour=local.hour - local.hour % 6, minute=0, second=0, microsecond=0)
    return boundary.astimezone(timezone.utc)


def scheduled_pair_saved(data, pack_history, slot):
    # Both histories are pushed in one commit. Manual refreshes may be newer.
    key = workshop.utc_stamp(slot)
    runs = {row["collection_run_id"] for row in pack_history
            if row.get("collection_slot") == key and row.get("collection_run_id")}
    if not runs:
        return False
    with (data / "history.jsonl").open(encoding="utf8") as history:
        for line in history:
            if key in line:
                row = json.loads(line)
                if (row.get("collection_trigger") == "schedule" and row.get("collection_slot") == key
                        and row.get("collection_run_id") in runs):
                    return True
    return False


def collect(root, started, run_id, trigger, *, fresh=False):
    data = root / "data"
    latest = repacks.read_json(data / "latest.json")
    pack_history = repacks.history_rows(data)
    slot = six_hour_slot(started)
    if trigger == "schedule" and scheduled_pair_saved(data, pack_history, slot):
        print(f"Scheduled pair already published for {workshop.utc_stamp(slot)}")
        return None
    saved_summary = root / "reports" / "combined.json"
    if saved_summary.exists() and pack_history:
        saved = repacks.read_json(saved_summary)
        pack_latest = pack_history[-1]
        verified_pair = all(
            saved[key] == latest.get(key) == pack_latest.get(key)
            for key in ("collection_run_id", "collection_slot")
        ) and (
            saved["direct"]["collected_at"] == latest["collected_at"]
            and saved["indirect"]["collected_at"] == pack_latest["collected_at"]
        )
        if verified_pair and saved["collection_run_id"] == run_id:
            print(f"Verified pair already saved for slot {saved['collection_slot']}")
            return None

    history = workshop.collection_history(data, latest, started, run_id)
    known_ids, original_ids, discovery = workshop.discover_collection_ids(history)
    registered = repacks.registry(data, known_ids)
    details, receipts = fetch_with_receipts(original_ids | registered.keys())
    packs, excluded = checked_repacks(registered, details, receipts)
    direct_at = max(receipts[item_id] for item_id in original_ids)
    repack_at = max((receipts[row["id"]] for row in packs), default=direct_at)
    if direct_at <= workshop.timestamp(latest["collected_at"]):
        raise ValueError("Original observation timestamps must increase")
    if pack_history and repack_at <= workshop.timestamp(pack_history[-1]["collected_at"]):
        raise ValueError("Repack observation timestamps must increase")
    history = workshop.collection_history(data, latest, direct_at, run_id)

    direct = workshop.build_snapshot(
        {item_id: details[item_id] for item_id in sorted(original_ids)},
        history, known_ids, discovery, direct_at, slot, run_id, trigger,
    )
    indirect = repacks.repack_snapshot(packs, repack_at, slot, run_id)
    if excluded:
        indirect["unavailable"] = excluded
        print("::warning::Partial repack coverage. Rechecking next run: " + ", ".join(excluded))
    summary = combined_summary(direct, indirect)
    if excluded:
        summary["indirect"].update(coverage="partial", unavailable=excluded)
        summary["deduplicated_combined"]["coverage"] = "partial"
    adoption_path = root / "reports" / "servers_summary.json"
    adoption = repacks.read_json(adoption_path) if adoption_path.exists() else None
    summary["server_adoption"] = portfolio_section(adoption, now_utc())
    previous_repack = pack_history[-1] if pack_history else repacks.read_json(data / "repack_audit_baseline.json")
    write_pair(root, direct, indirect, previous_repack, registered, summary)
    print(json.dumps({
        "collection_run_id": run_id,
        "collection_slot": summary["collection_slot"],
        "direct_collected_at": direct["collected_at"],
        "repack_collected_at": indirect["collected_at"],
        "combined": summary["deduplicated_combined"],
    }))
    return summary


if __name__ == "__main__":
    try:
        result = collect(
            Path(__file__).resolve().parents[1],
            now_utc(),
            os.environ.get("GITHUB_RUN_ID") or str(uuid4()),
            os.environ.get("GITHUB_EVENT_NAME", "manual"),
            fresh="--fresh" in sys.argv,
        )
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as out:
                print("collected=" + ("true" if result else "false"), file=out)
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"Coordinated collection rejected: {error}")
