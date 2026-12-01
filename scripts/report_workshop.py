"""Build the twice-daily report from the two latest coordinated Steam collections."""
import argparse
import json
import os
from collections import deque
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .collect_workshop import TIMEZONE, timestamp
from .render_workshop import markdown_clean


def last_pair(root):
    data = root / "data"
    history = {}
    for key, filename in (("direct", "history.jsonl"), ("packs", "repack_history.jsonl")):
        with (data / filename).open(encoding="utf-8") as stream:
            history[key] = [json.loads(line) for line in deque((line for line in stream if line.strip()), maxlen=2)]
    if not history["direct"] or not history["packs"]:
        raise ValueError("Missing Workshop or repack collection")
    current = history["direct"][-1], history["packs"][-1]
    summary = json.loads((root / "reports/combined.json").read_text(encoding="utf-8"))
    for frame, section in zip(current, ("direct", "indirect")):
        if (not frame.get("collection_run_id") or frame["collection_run_id"] != summary["collection_run_id"]
                or frame["collection_slot"] != summary["collection_slot"]
                or frame["collected_at"] != summary[section]["collected_at"]):
            raise ValueError("Report inputs do not match the verified combined collection")
    previous = tuple(rows[-2] if len(rows) == 2 else None for rows in history.values())
    return current, previous


def metrics(direct, packs):
    result = dict(direct["totals"]) if direct else {}
    subscriptions = result.get("subscribers")
    visitors = result.get("visitors")
    result["ratio"] = subscriptions * 100 / visitors if visitors else None
    if packs:
        counts = {row["id"]: row["subscribers"] for row in packs["packs"]}
        if len(counts) != len(packs["packs"]):
            raise ValueError("Duplicate repack listing")
        result["indirect"] = sum(counts.values())
        if direct and direct.get("collection_run_id") == packs.get("collection_run_id") and direct.get("collection_slot") == packs.get("collection_slot"):
            result["combined"] = subscriptions + result["indirect"]
    return result


def change(current, previous, percent=False):
    if current is None or previous is None:
        return "—"
    delta = current - previous
    if percent:
        return f"{round(delta, 1) or 0:+.1f} pp"
    return f"{delta:+,}"


def local_time(frame):
    return timestamp(frame["collected_at"]).astimezone(ZoneInfo(TIMEZONE)).strftime("%Y-%m-%d %I:%M:%S %p %Z")


def build_report(root):
    (direct, packs), (old_direct, old_packs) = last_pair(root)
    now, before = metrics(direct, packs), metrics(old_direct, old_packs)
    fields = []
    for key, title in (("subscribers", "Direct Subscriptions"), ("visitors", "Unique Visitors"),
                       ("favorites", "Favorites"), ("ratio", "Conversion Ratio"),
                       ("indirect", "Confirmed Repack Subscriptions"), ("combined", "Combined Distribution")):
        value = now[key]
        display = "—" if value is None else f"{value:.1f}%" if key == "ratio" else f"{value:,}"
        fields.append((title, display, change(value, before.get(key), key == "ratio")))
    lines = ["# MTVM Workshop report", "", f"**Collected** · {local_time(direct)}",
             f"**Confirmed repacks retrieved** · {local_time(packs)}", ""]
    if old_direct:
        lines.extend([f"**Previous original collection** · {local_time(old_direct)}", ""])
    if old_packs:
        lines.extend([f"**Previous repack collection** · {local_time(old_packs)}", ""])
    lines.extend(["| Portfolio metric | Current | Δ |", "|---|---:|---:|"])
    lines.extend(f"| {title} | {value} | {delta} |" for title, value, delta in fields)
    lines.extend(["", "Visitors are unique per Workshop item. Conversion is direct subscriptions divided by "
                  "cumulative item visitors. Combined distribution counts subscriptions once per original or "
                  "confirmed repack listing. One user can subscribe to several listings.", "",
                  "| Mod | Workshop ID | Subs (Δ) | Visitors (Δ) | Favorites (Δ) |", "|---|---:|---:|---:|---:|"])
    previous_items = {row["id"]: row for row in (old_direct or {}).get("items", [])}
    movers = []
    for row in sorted(direct["items"], key=lambda r: (-r["visitors"], r["name"])):
        old = previous_items.get(row["id"])
        cells = []
        for key in ("subscribers", "visitors", "favorites"):
            delta = change(row[key], old[key]) if old else "new" if old_direct else "—"
            cells.append(f"{row[key]:,} ({delta})")
        name = markdown_clean(row["name"])
        lines.append(f"| {name} | {row['id']} | " + " | ".join(cells) + " |")
        if old:
            deltas = [row[key] - old[key] for key in ("subscribers", "visitors", "favorites")]
            if any(deltas):
                movers.append((tuple(abs(d) for d in deltas), name,
                               f"{name}: {deltas[0]:+} subs, {deltas[1]:+} visitors, {deltas[2]:+} favs"))
        elif old_direct:
            movers.append(((row["subscribers"], row["visitors"], row["favorites"]), name,
                           f"{name}: new listing, {row['subscribers']} subs"))
    highlights = [m[2] for m in sorted(movers, key=lambda m: (tuple(-d for d in m[0]), m[1]))[:3]]
    compact = [f"{title}: **{value}** ({delta})" for title, value, delta in fields]
    compact.extend(["", "**Top movers**", *(highlights or ["No changes." if old_direct else "First observation."])])
    return "\n".join(lines) + "\n", {
        "allowed_mentions": {"parse": []},
        "embeds": [{"title": "MTVM Workshop · " + local_time(direct), "description": "\n".join(compact)[:4096]}],
    }


def notify(webhook, payload):
    if not webhook:
        return
    try:
        request = Request(webhook, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json",
                          "User-Agent": "MTVM-Workshop-Tracker/1.0"}, method="POST")
        with urlopen(request, timeout=8):
            pass
    except HTTPError as error:
        print(f"::warning::Discord returned HTTP {error.code}.")
    except (OSError, ValueError):
        print("::warning::Discord notification could not be delivered.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--notify-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report, payload = build_report(root)
    if args.notify_only:
        notify(os.environ.get("DISCORD_WEBHOOK_URL"), payload)
        return
    (root / "REPORT.md").write_text(report, encoding="utf-8", newline="\n")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8", newline="\n") as output:
            output.write(report)


if __name__ == "__main__":
    main()
