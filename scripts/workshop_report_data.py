"""Build Workshop reports from tracker snapshots and pre-tracker history."""
import json
import re
from dataclasses import dataclass
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__:
    from .collect_workshop import APP_ID, COUNTS, CREATOR, count, difference, ratio, sums, timestamp, utc_stamp, valid_id
else:
    from collect_workshop import APP_ID, COUNTS, CREATOR, count, difference, ratio, sums, timestamp, utc_stamp, valid_id

LOCAL = ZoneInfo("America/St_Johns")
REPORTED_SOURCE = "User-reported Workshop statistics"
PERIODS = {"12h": 12, "24h": 24, "7d": 168, "30d": 720}
AFTER_UPDATE = {"24h": 24, "48h": 48, "72h": 72, "7d": 168, "30d": 720}
REFERENCE_TOLERANCE = timedelta(hours=2)
FRESH_FOR = timedelta(hours=2)
MIN_VISITORS = 30
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+){0,2})(?![\w.])", re.I)


@dataclass
class Observation:
    when: datetime
    items: dict
    totals: dict

    @classmethod
    def read(cls, data):
        if data.get("creator_steamid", CREATOR) != CREATOR or data.get("app_id", APP_ID) != APP_ID:
            raise ValueError("Snapshot is outside the MTVM DayZ portfolio")
        items = {row["id"]: row for row in data["items"]}
        if len(items) != len(data["items"]):
            raise ValueError("Snapshot has duplicate Workshop IDs")
        for row in items.values():
            for key in COUNTS:
                count(row[key], key)
        totals = sums(items.values())
        if any(totals[key] != data["totals"][key] for key in COUNTS):
            raise ValueError("Portfolio totals disagree with Workshop rows")
        return cls(timestamp(data["collected_at"]), items, totals)


def read_observations(data):
    baseline = json.loads((data / "baseline.json").read_text(encoding="utf-8"))
    with (data / "history.jsonl").open(encoding="utf-8") as source:
        snapshots = [json.loads(line) for line in source if line.strip()]
    if not snapshots or snapshots[0] != baseline:
        snapshots.insert(0, baseline)
    frames = [Observation.read(snapshot) for snapshot in snapshots]
    if any(a.when >= b.when for a, b in zip(frames, frames[1:])):
        raise ValueError("Workshop history timestamps must strictly increase")
    latest = json.loads((data / "latest.json").read_text(encoding="utf-8"))
    latest_frame = Observation.read(latest)
    if (latest_frame.when != frames[-1].when or latest_frame.totals != frames[-1].totals
            or latest_frame.items.keys() != frames[-1].items.keys()
            or any(difference(row, frames[-1].items[item_id]) != dict.fromkeys(COUNTS, 0)
                   for item_id, row in latest_frame.items.items())):
        raise ValueError("Latest statistics do not match the last history row")
    if latest["source"] != "Steam Workshop API":
        raise ValueError("Latest statistics must be a verified Steam collection")
    return frames, latest


def read_reported_history(path, first_verified):
    if not path.exists():
        return None
    history = json.loads(path.read_text(encoding="utf-8"))
    if history["source"] != REPORTED_SOURCE or history["reporting_timezone"] != LOCAL.key:
        raise ValueError("User-reported history must identify its source and Newfoundland timezone")
    first_verified_date = first_verified.astimezone(LOCAL).date()
    previous_date = date.min
    seen = set()
    for observation in history["observations"]:
        day = date.fromisoformat(observation["date"])
        clock, period = observation.get("time"), observation.get("period")
        if clock is None:
            if period not in {"morning", "evening"}:
                raise ValueError("A reported snapshot needs a local time or a recorded day part")
        elif period is not None or datetime.strptime(clock, "%H:%M").strftime("%H:%M") != clock:
            raise ValueError("Reported times must use their original local minute precision")
        identity = (day, clock or period)
        if day >= first_verified_date or day < previous_date or identity in seen:
            raise ValueError("Reported history must be ordered, unique, and older than tracker history")
        previous_date = day
        seen.add(identity)
        mods = count(observation["mods"], "reported mod count")
        totals = observation["totals"]
        for key in COUNTS:
            count(totals[key], f"reported {key}")
        subscribers = observation.get("subscribers_by_id", {})
        if any(not valid_id(item_id) for item_id in subscribers):
            raise ValueError("Reported counts need valid Workshop IDs")
        sum_subscribers = sum(count(value, "reported subscribers") for value in subscribers.values())
        if len(subscribers) > mods or sum_subscribers > totals["subscribers"] or (
            len(subscribers) == mods and sum_subscribers != totals["subscribers"]
        ):
            raise ValueError("Reported item counts disagree with the reported portfolio total")
    for event in history.get("events", []):
        date.fromisoformat(event["date"])
    return history


def compare_reported(reference, current):
    totals = reference["totals"]
    net = difference(current.totals, totals)
    mods = len(current.items) - reference["mods"]
    comparison = {
        "reference": reference,
        "net": net,
        "percent_change": {key: round(net[key] / totals[key] * 100, 1) if totals[key] else None
                           for key in COUNTS},
        "mod_count_change": mods,
        "mod_count_percent_change": round(mods / reference["mods"] * 100, 1) if reference["mods"] else None,
        "baseline_conversion_pct": ratio(totals["subscribers"], totals["visitors"]),
        "conversion_change_pp": (
            round(100 * (current.totals["subscribers"] / current.totals["visitors"]
                         - totals["subscribers"] / totals["visitors"]), 1)
            if totals["visitors"] and current.totals["visitors"] else None
        ),
        "per_mod_subscribers": {},
        "subscriber_growth": None,
    }
    reference_date = date.fromisoformat(reference["date"])
    before = reference.get("subscribers_by_id", {})
    per_mod = comparison["per_mod_subscribers"]
    for item_id, row in current.items.items():
        published_at = row.get("published_at")
        if item_id in before:
            per_mod[item_id] = {"baseline": before[item_id], "net": row["subscribers"] - before[item_id]}
        elif published_at and timestamp(published_at).astimezone(LOCAL).date() > reference_date:
            per_mod[item_id] = {"baseline": None, "net": row["subscribers"]}
    if (
        len(before) == reference["mods"]
        and before.keys() <= current.items.keys()
        and len(per_mod) == len(current.items)
    ):
        existing = sum(per_mod[item_id]["net"] for item_id in before)
        comparison["subscriber_growth"] = {"existing_mods": existing, "new_releases": net["subscribers"] - existing}
    return comparison


def version(title):
    match = VERSION.search(title or "")
    return match.group(1) if match else None


def display_names(frames):
    labels = {}
    for frame in frames:
        for item_id, row in frame.items.items():
            name = row.get("name") or row.get("title") or item_id
            clean = re.sub(r"^MTVM(?:\s*[-–]\s*|\s+|(?=\d))", "", name)
            labels[item_id] = clean or name
    counts = Counter(labels.values())
    return {item_id: name if counts[name] == 1 else f"{name} ({item_id})"
            for item_id, name in labels.items()}


def first_seen(frames):
    first = {}
    for frame in frames:
        for item_id, row in frame.items.items():
            first.setdefault(item_id, (frame.when, row))
    return first


def compare(current, reference, first):
    if reference is None:
        return None
    ids = current.items.keys()
    matched = ids & reference.items.keys()
    added = ids - reference.items.keys()
    removed = reference.items.keys() - ids
    initial = sums(first[item_id][1] for item_id in added)
    return {
        "reference_at": utc_stamp(reference.when),
        "net": difference(current.totals, reference.totals),
        "same_mods": difference(
            sums(current.items[item_id] for item_id in matched),
            sums(reference.items[item_id] for item_id in matched),
        ),
        "added_first_counts": initial,
        "added_later_growth": difference(sums(current.items[item_id] for item_id in added), initial),
        "added_ids": sorted(added),
        "removed_ids": sorted(removed),
        "removed_last_counts": sums(reference.items[item_id] for item_id in removed),
        "per_mod": {
            item_id: difference(current.items[item_id], reference.items[item_id])
            for item_id in sorted(matched)
        },
    }


def comparisons(frames, first):
    current = frames[-1]
    references = {"previous": frames[-2] if len(frames) > 1 else None}
    for name, hours in PERIODS.items():
        target = current.when - timedelta(hours=hours)
        references[name] = next(
            (frame for frame in reversed(frames) if target - REFERENCE_TOLERANCE <= frame.when <= target),
            None,
        )
    references["all_time"] = frames[0] if len(frames) > 1 else None
    return {name: compare(current, frame, first) for name, frame in references.items()}


def milestone(target, value, observations, names=None):
    reached = next(((frame, winners) for frame, winners in observations if winners), None)
    return {
        "target": target,
        "current": value,
        "percent": round(value * 100 / target, 1),
        "remaining": max(0, target - value),
        "first_observed_at": utc_stamp(reached[0].when) if reached else None,
        "first_mods": [names[item_id] for item_id in reached[1]] if names and reached else [],
    }


def milestones(frames, names):
    current = frames[-1]
    leader = max(current.items, key=lambda item_id: current.items[item_id]["subscribers"])
    individual = milestone(
        100, current.items[leader]["subscribers"],
        ((frame, [item_id for item_id, row in frame.items.items() if row["subscribers"] >= 100])
         for frame in frames),
        names,
    )
    portfolio = [
        milestone(target, current.totals["subscribers"],
                  ((frame, frame.totals["subscribers"] >= target) for frame in frames))
        for target in (300, 500, 1000)
    ]
    return {"leader": names[leader], "individual": individual, "portfolio": portfolio,
            "next_portfolio_target": next((goal["target"] for goal in portfolio
                                           if goal["first_observed_at"] is None), None)}


def release_events(frames, benchmarks_file):
    releases, previous, changes = {}, {}, []
    for frame in frames:
        for item_id, row in frame.items.items():
            released_at = row.get("published_at")
            if released_at and timestamp(released_at) <= frame.when:
                releases.setdefault(item_id, timestamp(released_at))
            prior = previous.get(item_id)
            previous[item_id] = (frame, row)
            if not prior:
                continue
            old_frame, old = prior
            new_version, old_version = version(row.get("title")), version(old.get("title"))
            version_changed = new_version and old_version and new_version != old_version
            steam_stamp = row.get("steam_updated_at")
            known_stamp = timestamp(steam_stamp) if steam_stamp else None
            observed_update = known_stamp and old_frame.when < known_stamp <= frame.when
            if version_changed or observed_update:
                changes.append({
                    "id": item_id, "type": "Version update" if version_changed else "Steam update",
                    "label": f"v{old_version} → v{new_version}" if version_changed else "Workshop timestamp changed",
                    "at": utc_stamp(known_stamp or frame.when) if observed_update else utc_stamp(frame.when),
                    "timing": "Steam timestamp" if observed_update else "First observed",
                    "previous_at": utc_stamp(old_frame.when),
                })
    events = [
        {"id": item_id, "type": "Release", "label": "Workshop listing created", "at": utc_stamp(when),
         "timing": "Steam creation timestamp"}
        for item_id, when in releases.items()
    ] + changes
    if benchmarks_file.exists():
        for group in json.loads(benchmarks_file.read_text(encoding="utf-8")):
            for item_id in group["ids"]:
                events.append({
                    "id": item_id, "type": "Update benchmark", "label": group["label"],
                    "at": group.get("update_at"), "timing": "Verified event" if group.get("update_at") else "Update time unverified",
                    "previous_at": group["baseline_at"],
                })
    for event in events:
        apply_event_windows(event, frames)
    return sorted(events, key=lambda event: (timestamp(event["at"] or event["previous_at"]), event["id"]),
                  reverse=True)


def apply_event_windows(event, frames):
    item_id = event["id"]
    observed = [frame for frame in frames if item_id in frame.items]
    before = next((frame for frame in observed
                   if utc_stamp(frame.when) == event.get("previous_at")), None)
    event["baseline"] = before.items[item_id] if before else None
    event["latest_delta"] = difference(observed[-1].items[item_id], event["baseline"]) if before else None
    event["windows"] = dict.fromkeys(AFTER_UPDATE)
    if not event["at"]:
        return
    reference_time = timestamp(event["at"])
    for name, hours in AFTER_UPDATE.items():
        target = reference_time + timedelta(hours=hours)
        match = next((frame for frame in observed
                      if target <= frame.when <= target + REFERENCE_TOLERANCE), None)
        if match and (before or event["type"] == "Release"):
            event["windows"][name] = {
                "at": utc_stamp(match.when),
                "value": {key: match.items[item_id][key] for key in COUNTS},
                "delta": difference(match.items[item_id], event["baseline"]) if before else None,
            }


def highlights(frames, rows, previous, names):
    deltas = previous["per_mod"] if previous else {}
    output = {}
    for label, metric, sign in (("subscriber_gains", "subscribers", 1),
                                ("visitor_gains", "visitors", 1),
                                ("subscriber_losses", "subscribers", -1)):
        entries = [(names[item_id], delta[metric]) for item_id, delta in deltas.items()
                   if delta[metric] * sign > 0]
        output[label] = sorted(entries, key=lambda pair: pair[1] * sign, reverse=True)[:3]
    peaks = {}
    for frame in frames[:-1]:
        for item_id, row in frame.items.items():
            peaks[item_id] = max(peaks.get(item_id, 0), row.get("subscriber_peak", row["subscribers"]),
                                 row["subscribers"])
    output["peaks"] = [(row["name"], row["subscribers"]) for row in rows
                       if row["id"] in peaks and row["subscribers"] > peaks[row["id"]]]
    eligible = [row for row in rows if row["visitors"] >= MIN_VISITORS]
    output["top_ratios"] = [(row["name"], row["conversion_pct"])
                            for row in sorted(eligible, key=lambda row: row["conversion_pct"], reverse=True)[:3]]
    output["low_ratios"] = [(row["name"], row["conversion_pct"]) for row in eligible
                            if row["conversion_pct"] < 25]
    output["small_samples"] = [(row["name"], row["visitors"]) for row in rows if row["visitors"] < MIN_VISITORS]
    return output


def build_report(data):
    data = Path(data)
    frames, latest = read_observations(data)
    current = frames[-1]
    reported = read_reported_history(data / "reported_history.json", frames[0].when)
    if reported and reported["observations"]:
        reported["comparison"] = compare_reported(reported["observations"][0], current)
    first = first_seen(frames)
    names = display_names(frames)
    changes = comparisons(frames, first)
    previous = changes["previous"]
    ordered = sorted(current.items.values(), key=lambda row: -row["visitors"])
    rows = [{
        "id": row["id"], "name": names[row["id"]], **{key: row[key] for key in COUNTS},
        "conversion_pct": ratio(row["subscribers"], row["visitors"]),
        "delta": previous["per_mod"].get(row["id"]) if previous else None,
        "newly_tracked": bool(previous and row["id"] in previous["added_ids"]),
    } for row in ordered]
    events = release_events(frames, data / "update_benchmarks.json")
    active_ids = set(current.items)
    totals = {**current.totals, "conversion_pct": ratio(current.totals["subscribers"], current.totals["visitors"])}
    return frames, names, {
        "collected_at": utc_stamp(current.when), "reporting_timezone": "America/St_Johns",
        "fresh_until": utc_stamp(current.when + FRESH_FOR), "source": latest["source"],
        "collection_run_id": latest.get("collection_run_id"), "count": len(rows),
        "discovery": latest.get("discovery"), "rows": rows, "totals": totals,
        "changes": changes, "reported_history": reported, "milestones": milestones(frames, names),
        "highlights": highlights(frames, rows, previous, names),
        "events": [{**event, "name": names[event["id"]]} for event in events if event["id"] in active_ids],
    }
