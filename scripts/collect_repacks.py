import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__:
    from .collect_workshop import (
        APP_ID, COUNTS, CREATOR, TIMEZONE, count, fetch_details, hourly_slot,
        timestamp, utc_stamp, valid_id,
    )
else:
    from collect_workshop import (
        APP_ID, COUNTS, CREATOR, TIMEZONE, count, fetch_details, hourly_slot,
        timestamp, utc_stamp, valid_id,
    )


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def registry(data, originals):
    packs = {}
    for row in read_json(data / "repack_registry.json")["packs"]:
        item_id, original_ids = row["id"], row["original_ids"]
        if (
            not valid_id(item_id) or item_id in originals or item_id in packs
            or not original_ids or len(set(original_ids)) != len(original_ids)
            or any(not valid_id(original_id) for original_id in original_ids)
        ):
            raise ValueError(f"Invalid repack registry entry for {item_id}")
        packs[item_id] = sorted(original_ids)
    return packs


def get_packs(registered):
    return validate_packs(fetch_details(sorted(registered)), registered)


def validate_packs(details, registered):
    if details.keys() != registered.keys():
        raise ValueError("Missing or unexpected confirmed repack IDs")
    rows = []
    for item_id, detail in details.items():
        creator = str(detail.get("creator", ""))
        if (
            type(detail.get("result")) is not int or detail["result"] != 1
            or not valid_id(creator) or creator == CREATOR
            or str(detail.get("consumer_app_id")) != str(APP_ID)
            or detail.get("visibility", 0) != 0 or detail.get("banned", False)
        ):
            raise ValueError(f"Steam repack {item_id} is unavailable or out of scope")
        title = detail.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"Steam omitted the title for repack {item_id}")
        rows.append({
            "id": item_id, "title": title, "original_ids": registered[item_id],
            **{key: count(detail.get(steam_key), f"{steam_key} for {item_id}")
               for key, steam_key in COUNTS.items()},
        })
    return rows


def label(snapshot):
    if "collected_at" not in snapshot:
        return datetime.fromisoformat(snapshot["observed_on"]).strftime("%B %d, %Y") + " (audit date)"
    return timestamp(snapshot["collected_at"]).astimezone(ZoneInfo(TIMEZONE)).strftime(
        "%B %d, %Y at %H:%M:%S %Z"
    )


def title_cell(title, item_id):
    clean_title = " ".join(title.split()).replace("|", "&#124;")
    clean_title = clean_title.replace("[", "&#91;").replace("]", "&#93;")
    return f"[{clean_title}](https://steamcommunity.com/sharedfiles/filedetails/?id={item_id})"


def subscription_delta(current, previous):
    if current.keys() != previous.keys():
        return "—"
    return f"{sum(current.values()) - sum(previous.values()):+,}"


def coverage_notice(snapshot):
    missing = ", ".join(sorted(snapshot["unavailable"]))
    return (f"> **Partial coverage** - Steam could not provide counts for {missing}. "
            "Repack and combined totals exclude these listings. A coverage change is not a subscription loss.")


def render(snapshot, previous, direct, registered, failure):
    rows = sorted(snapshot["packs"], key=lambda row: (-row["subscribers"], row["id"]))
    current_counts = {row["id"]: row["subscribers"] for row in rows}
    old_rows = previous["packs"] if previous else []
    previous_counts = {row["id"]: row["subscribers"] for row in old_rows}
    lines = [
        "# MTVM Workshop repack subscriptions",
        "",
        f"**{direct['totals']['subscribers']:,} direct subscriptions** · "
        f"**{sum(current_counts.values()):,} confirmed-pack subscriptions** · "
        f"**{len(rows)} measured packs**",
        "",
        f"**Direct collection** · {label(direct)} · Steam Workshop API",
        "",
        f"**Repack collection** · {label(snapshot)} · {snapshot['source']}",
    ]
    if previous:
        lines.extend(["", f"**Repack comparison** · {label(previous)} · {previous['source']}", ""])
        change = subscription_delta(current_counts, previous_counts)
        if change == "—":
            lines.append("The tracked pack set changed. Compare individual packs for subscription changes.")
        else:
            lines.append(f"**Portfolio repack change** · {change} subscriptions")
    if failure:
        lines.extend(["", f"> **Stale repack data.** Steam collection failed at {failure}. "
                           "The last complete snapshot is shown."])
    if snapshot.get("unavailable"):
        lines.extend(["", coverage_notice(snapshot)])
    elif registered != {row["id"]: sorted(row["original_ids"]) for row in rows}:
        lines.extend(["", "> This snapshot predates changes to the confirmed repack registry."])
    lines.extend([
        "",
        "A repack subscription is a Steam subscription to a third-party pack containing the mod. "
        "A pack appears once in the portfolio total and contributes to each mod it contains. "
        "Subscribers can overlap across packs and original listings. Server installations are a separate metric.",
        "",
        "## By original mod",
        "",
        "| Original mod | Direct subscriptions | Confirmed packs | Pack subscriptions | Pack change |",
        "|---|---:|---:|---:|---:|",
    ])
    names = {item["id"]: item["name"] for item in direct["items"]}
    for item in direct["items"]:
        item_id = item["id"]
        current = {row["id"]: row["subscribers"] for row in rows if item_id in row["original_ids"]}
        old = {row["id"]: row["subscribers"] for row in old_rows if item_id in row["original_ids"]}
        change = subscription_delta(current, old) if previous else "—"
        lines.append(
            f"| {title_cell(item['name'], item_id)} | {item['subscribers']:,} | {len(current)} | "
            f"{sum(current.values()):,} | {change} |"
        )
    lines.extend([
        "",
        "## Confirmed third-party packs",
        "",
        "| Workshop pack | MTVM mods included | Subscribers | Change | Visitors | Favorites |",
        "|---|---|---:|---:|---:|---:|",
    ])
    for row in rows:
        item_id = row["id"]
        mods = ", ".join(
            names.get(original_id, original_id).replace("|", "&#124;")
            for original_id in row["original_ids"]
        )
        change = f"{row['subscribers'] - previous_counts[item_id]:+,}" if item_id in previous_counts else "—"
        lines.append(
            f"| {title_cell(row['title'], item_id)} | {mods} | {row['subscribers']:,} | "
            f"{change} | {row['visitors']:,} | {row['favorites']:,} |"
        )
    lines.extend([
        "",
        "A zero pack count means no confirmed pack in this snapshot. Coverage grows as confirmed packs "
        "are added to the [registry](../data/repack_registry.json).",
        "",
    ])
    return "\n".join(lines)


def history_rows(data):
    path = data / "repack_history.jsonl"
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def repack_snapshot(packs, collected, slot, run_id):
    return {
        "collected_at": utc_stamp(collected),
        "collected_at_local": collected.astimezone(ZoneInfo(TIMEZONE)).isoformat(),
        "collection_slot": utc_stamp(slot),
        "collection_run_id": run_id,
        "source": "Steam Workshop API",
        "packs": packs,
    }


def update(data, report, *, baseline_only=False):
    direct = read_json(data / "latest.json")
    registered = registry(data, {item["id"] for item in direct["items"]})
    baseline = read_json(data / "repack_audit_baseline.json")
    history_path = data / "repack_history.jsonl"
    history = history_rows(data)
    snapshot = history[-1] if history else baseline
    previous = history[-2] if len(history) >= 2 else baseline if history else None
    failure = None
    now = datetime.now(timezone.utc)
    slot = utc_stamp(hourly_slot(now))
    if not baseline_only and snapshot.get("collection_slot") != slot:
        try:
            packs = get_packs(registered)
        except (OSError, KeyError, ValueError, TypeError) as error:
            failure = label({"collected_at": utc_stamp(datetime.now(timezone.utc))})
            print(f"::warning::Repack collection rejected. Last complete snapshot retained. {error}")
        else:
            collected = datetime.now(timezone.utc)
            previous, snapshot = snapshot, repack_snapshot(
                packs, collected, hourly_slot(collected), os.environ.get("GITHUB_RUN_ID")
            )
            temp = history_path.with_suffix(".tmp")
            temp.write_text(
                "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in [*history, snapshot]),
                encoding="utf-8", newline="\n",
            )
            temp.replace(history_path)
            print(f"Collected {len(packs)} confirmed packs at {snapshot['collected_at']}")
    temp = report.with_suffix(".tmp")
    temp.write_text(render(snapshot, previous, direct, registered, failure), encoding="utf-8", newline="\n")
    temp.replace(report)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    update(root / "data", root / "reports" / "repacks.md", baseline_only="--baseline-only" in sys.argv)
