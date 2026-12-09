"""Build Workshop reports from tracker snapshots and pre-tracker history."""
import json
import re
from dataclasses import dataclass
from collections import Counter
from datetime import date, datetime, timedelta, timezone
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
SERVER_FRESH_FOR = timedelta(hours=4)
MIN_VISITORS = 30
TARGET_REPORT_HOURS = (10, 22)
SCHEDULE_WINDOW_EARLY = timedelta(minutes=10)
SCHEDULE_WINDOW_LATE = timedelta(hours=4)
VISITOR_NOTIFY_THRESHOLD = 5
CONVERSION_BANDS = (
    ("Green", "≥ 40%", 40.0, None),
    ("Blue", "30–39.9%", 30.0, 40.0),
    ("Yellow", "25–29.9%", 25.0, 30.0),
    ("Red", "< 25%", None, 25.0),
)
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
    results = {name: compare(current, frame, first) for name, frame in references.items()}
    for name, result in results.items():
        if result:
            result["elapsed_seconds"] = (current.when - references[name].when).total_seconds()
    return results


def nearest_comparisons(frames, first, strict):
    current = frames[-1]
    nearest = {}
    for name, hours in PERIODS.items():
        if strict[name] or len(frames) < 2:
            continue
        target = current.when - timedelta(hours=hours)
        reference = min(frames[:-1], key=lambda frame: abs(frame.when - target))
        nearest[name] = {**compare(current, reference, first),
                         "elapsed_seconds": (current.when - reference.when).total_seconds()}
    return nearest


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
                    "at": group.get("update_at"), "timing": "Author-provided time" if group.get("update_at") else "Author benchmark, time unverified",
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
    event["checkpoints"] = {}
    if not event["at"]:
        return
    reference_time = timestamp(event["at"])
    for name, hours in AFTER_UPDATE.items():
        target = reference_time + timedelta(hours=hours)
        # Historical observations are append-only. The earliest qualifying observation
        # remains fixed as later frames arrive, including during overlapping updates.
        eligible = [frame for frame in observed if frame.when >= reference_time]
        preceding = next((frame for frame in reversed(eligible) if frame.when < target), None)
        following = next((frame for frame in eligible if frame.when >= target), None)

        def point(frame):
            if not frame:
                return None
            return {"at": utc_stamp(frame.when), "offset_seconds": (frame.when - target).total_seconds(),
                    "value": {key: frame.items[item_id][key] for key in COUNTS},
                    "delta": difference(frame.items[item_id], event["baseline"]) if before else None}

        event["checkpoints"][name] = {"target": utc_stamp(target), "before": point(preceding),
                                      "at_or_after": point(following)}
        match = following if following and following.when <= target + REFERENCE_TOLERANCE else None
        if match and (before or event["type"] == "Release"):
            event["windows"][name] = {
                "at": utc_stamp(match.when), "offset_seconds": (match.when - target).total_seconds(),
                "value": {key: match.items[item_id][key] for key in COUNTS},
                "delta": difference(match.items[item_id], event["baseline"]) if before else None,
            }


def checkpoint_text(point, text):
    if not point or not point.get("offset_seconds"):
        return text
    return f"{text} (+{point['offset_seconds'] / 60:.1f} min late)"


def highlights(frames, rows, previous, names):
    deltas = previous["per_mod"] if previous else {}
    output = {}
    for label, metric, sign in (("subscriber_gains", "subscribers", 1),
                                ("visitor_gains", "visitors", 1),
                                ("subscriber_losses", "subscribers", -1)):
        entries = [(names[item_id], delta[metric]) for item_id, delta in deltas.items()
                   if delta[metric] * sign > 0]
        output[label] = sorted(entries, key=lambda pair: pair[1] * sign, reverse=True)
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
        "conversion_bands": summarize_conversion_bands(rows),
        "nearest": nearest_comparisons(frames, first, changes),
        "changes": changes, "reported_history": reported, "milestones": milestones(frames, names),
        "highlights": highlights(frames, rows, previous, names),
        "events": [{**event, "name": names[event["id"]]} for event in events if event["id"] in active_ids],
    }


def conversion_band(conversion_pct):
    """Classify conversion ratio into Green (>=40%), Blue (30-39.9%), Yellow (25-29.9%), or Red (<25%)."""
    if conversion_pct is None:
        return "Unmeasured"
    if conversion_pct >= 40.0:
        return "Green"
    if conversion_pct >= 30.0:
        return "Blue"
    if conversion_pct >= 25.0:
        return "Yellow"
    return "Red"


def summarize_conversion_bands(rows):
    """Group mods by conversion band, flagging samples below MIN_VISITORS."""
    grouped = {name: {"label": band_label, "mods": []} for name, band_label, _, _ in CONVERSION_BANDS}
    for row in rows:
        band = conversion_band(row.get("conversion_pct"))
        if band in grouped:
            grouped[band]["mods"].append({
                "id": row["id"],
                "name": row["name"],
                "conversion_pct": row["conversion_pct"],
                "visitors": row["visitors"],
                "small_sample": row["visitors"] < MIN_VISITORS,
            })
    return grouped


def _read_optional_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def scheduled_delivery_slot(now_utc):
    """Return local slot ID for 10:00 AM / 10:00 PM America/St_Johns across NST & NDT within window."""
    local_now = now_utc.astimezone(LOCAL)
    for offset in (-1, 0, 1):
        day = local_now.date() + timedelta(days=offset)
        for hour in TARGET_REPORT_HOURS:
            target = datetime(day.year, day.month, day.day, hour, 0, tzinfo=LOCAL)
            delta = local_now - target
            if -SCHEDULE_WINDOW_EARLY <= delta <= SCHEDULE_WINDOW_LATE:
                return f"{target:%Y-%m-%dT%H:00}-{target.tzname()}", target
    return None, None


def verify_snapshot_bundle(root, now_utc=None):
    """Enforce data/latest.json vs reports/summary.json, creator/app, unique IDs, row sums, and server timestamps."""
    root = Path(root)
    data = root / "data"
    reports = root / "reports"
    now_utc = now_utc or datetime.now(timezone.utc)
    errors, warnings = [], []

    latest_path = data / "latest.json"
    summary_path = reports / "summary.json"
    combined_path = reports / "combined.json"
    if not latest_path.exists():
        return {"valid": False, "errors": ["Missing data/latest.json"], "warnings": []}

    latest = _read_optional_json(latest_path)
    summary = _read_optional_json(summary_path)
    combined = _read_optional_json(combined_path)
    try:
        frames, latest_verified = read_observations(data)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"valid": False, "errors": [f"History validation failed: {exc}"], "warnings": []}

    if latest_verified.get("creator_steamid") != CREATOR:
        errors.append(f"Creator SteamID mismatch: expected {CREATOR}, got {latest_verified.get('creator_steamid')}")
    if latest_verified.get("app_id") != APP_ID:
        errors.append(f"AppID mismatch: expected {APP_ID}, got {latest_verified.get('app_id')}")

    latest_ids = [row.get("id") for row in latest_verified.get("items", [])]
    if len(latest_ids) != len(set(latest_ids)) or any(not valid_id(str(i)) for i in latest_ids):
        errors.append("Duplicate or invalid Workshop IDs in data/latest.json")
    item_sums = sums(latest_verified.get("items", []))
    if any(item_sums[k] != latest_verified.get("totals", {}).get(k) for k in COUNTS):
        errors.append("data/latest.json totals do not equal verified row sums")

    if not summary:
        errors.append("Missing reports/summary.json")
    else:
        if summary.get("collected_at") != latest_verified.get("collected_at"):
            errors.append(
                f"summary.json collected_at ({summary.get('collected_at')}) disagrees with data/latest.json ({latest_verified.get('collected_at')})"
            )
        if summary.get("collection_run_id") != latest_verified.get("collection_run_id"):
            errors.append(
                f"summary.json collection_run_id ({summary.get('collection_run_id')}) disagrees with data/latest.json ({latest_verified.get('collection_run_id')})"
            )
        summary_ids = [row.get("id") for row in summary.get("rows", [])]
        if len(summary_ids) != len(set(summary_ids)) or set(summary_ids) != set(latest_ids):
            errors.append("reports/summary.json rows have duplicate or mismatched Workshop IDs")
        else:
            sum_rows = sums(summary.get("rows", []))
            if any(sum_rows[k] != summary.get("totals", {}).get(k) for k in COUNTS):
                errors.append("reports/summary.json totals disagree with row sums")

    repack_history_path = data / "repack_history.jsonl"
    repack_latest = None
    if repack_history_path.exists():
        lines = [json.loads(line) for line in repack_history_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        repack_latest = lines[-1] if lines else None
    else:
        lines = []
    if not combined:
        errors.append("Missing combined summary")
    if not repack_latest:
        errors.append("Missing repack history")
    if combined and repack_latest:
        for field in ("collection_run_id", "collection_slot"):
            if not latest_verified.get(field) or any(record.get(field) != latest_verified[field]
                                                     for record in (combined, repack_latest)):
                errors.append(f"Workshop pair has mismatched {field}")
        direct_rows = latest_verified["items"]
        packs = repack_latest["packs"]
        for section, rows in (("direct", direct_rows), ("indirect", packs),
                              ("deduplicated_combined", direct_rows + packs)):
            group = combined.get(section, {})
            totals = sums(rows)
            if group.get("listing_count") != len(rows) or any(
                    group.get("totals", {}).get(key) != totals[key] for key in COUNTS):
                errors.append(f"Invalid {section} counts or totals")
        if summary and any(difference(row, frames[-1].items[row["id"]]) != dict.fromkeys(COUNTS, 0)
                           for row in summary.get("rows", []) if row.get("id") in frames[-1].items):
            errors.append("Summary row differs from verified history")
        if combined.get("direct", {}).get("collected_at") != latest_verified.get("collected_at"):
            errors.append("reports/combined.json direct timestamp disagrees with data/latest.json")
        if combined.get("indirect", {}).get("collected_at") != repack_latest.get("collected_at"):
            errors.append("reports/combined.json indirect timestamp disagrees with repack_history.jsonl")
        pack_ids = [row.get("id") for row in packs]
        missing = repack_latest.get("unavailable", {})
        if combined["indirect"].get("unavailable", {}) != missing:
            errors.append("Repack coverage differs from combined summary")
        if missing:
            registered = {row["id"] for row in _read_optional_json(data / "repack_registry.json")["packs"]}
            if (not packs or set(pack_ids) & set(missing) or set(pack_ids) | set(missing) != registered
                    or any(combined[k].get("coverage") != "partial"
                           for k in ("indirect", "deduplicated_combined"))):
                errors.append("Invalid partial repack coverage")
        if len(pack_ids) != len(set(pack_ids)) or any(not valid_id(str(i)) for i in pack_ids):
            errors.append("Invalid or duplicate repack IDs in repack_history.jsonl")
        if set(pack_ids) & set(latest_ids):
            errors.append("Repack IDs overlap with original Workshop IDs")

    repack_delta = None
    previous = (summary or {}).get("changes", {}).get("previous")
    if previous and repack_latest:
        reference = timestamp(previous["reference_at"])
        with (data / "history.jsonl").open(encoding="utf8") as source:
            prior = next((r for r in (json.loads(line) for line in source if line.strip())
                          if timestamp(r["collected_at"]) == reference), None)
        if prior and prior.get("collection_run_id"):
            paired = next((r for r in reversed(lines[:-1]) if r.get("collection_run_id") == prior["collection_run_id"]
                           and r.get("collection_slot") == prior.get("collection_slot")), None)
            if paired and {p["id"] for p in paired["packs"]} == {p["id"] for p in repack_latest["packs"]}:
                repack_delta = difference(sums(repack_latest["packs"]), sums(paired["packs"]))["subscribers"]

    # Independent server validation (must NOT require direct timestamp == server timestamp).
    server_latest = _read_optional_json(data / "servers" / "latest.json")
    server_summary = _read_optional_json(reports / "servers_summary.json")
    server_attempt = _read_optional_json(data / "servers" / "attempt.json")
    server_history = (
        [json.loads(line) for line in (data / "servers" / "history.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        if (data / "servers" / "history.jsonl").exists() else []
    )
    server_stale = True
    server_older_than_direct = False
    server_fresh_until = None
    if server_latest:
        try:
            srv_when = timestamp(server_latest["collected_at"])
            srv_until = timestamp(server_latest.get("fresh_until") or utc_stamp(srv_when + SERVER_FRESH_FOR))
            server_fresh_until = utc_stamp(srv_until)
            server_stale = now_utc > srv_until
            server_older_than_direct = srv_when < frames[-1].when
            if server_summary and server_summary.get("collected_at") != server_latest.get("collected_at"):
                warnings.append("servers_summary.json timestamp differs from data/servers/latest.json")
            if server_summary and server_summary.get("collection_run_id") != server_latest.get("collection_run_id"):
                warnings.append("servers_summary.json run ID differs from data/servers/latest.json")
        except (KeyError, ValueError, TypeError) as exc:
            warnings.append(f"Invalid server snapshot timestamp: {exc}")
            server_latest = None
    else:
        warnings.append("Server inventory snapshot unavailable")

    direct_until = timestamp(summary["fresh_until"]) if summary and summary.get("fresh_until") else frames[-1].when + FRESH_FOR
    if repack_latest:
        direct_until = min(direct_until, timestamp(repack_latest["collected_at"]) + FRESH_FOR)
    direct_stale = now_utc > direct_until

    candidates = _read_optional_json(data / "repack_candidates.json")
    collections = _read_optional_json(data / "collections.json")
    repack_registry = _read_optional_json(data / "repack_registry.json")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "now_utc": utc_stamp(now_utc),
        "frames": frames,
        "latest": latest_verified,
        "summary": summary,
        "combined": combined,
        "repack_latest": repack_latest,
        "repack_history": lines,
        "repack_delta": repack_delta,
        "repack_registry": repack_registry,
        "server_latest": server_latest,
        "server_summary": server_summary,
        "server_attempt": server_attempt,
        "server_history": server_history,
        "candidates": candidates,
        "collections": collections,
        "direct_fresh_until": utc_stamp(direct_until),
        "direct_stale": direct_stale,
        "server_fresh_until": server_fresh_until,
        "server_stale": server_stale,
        "server_older_than_direct": server_older_than_direct,
    }


def classify_run_status(bundle, now_utc, *, workflow_runs=None, delivery_state=None, current_run_id=None):
    """Distinguish undispatched, queued, failed, no-new-snapshot, stale, and fresh/older-server states."""
    runs = sorted(workflow_runs or [], key=lambda row: row.get("created_at", ""), reverse=True)
    active_statuses = {"queued", "in_progress", "waiting", "pending", "requested"}
    workflow_state = "healthy"
    workflow_detail = "Recent workflow history nominal"

    active_run = next((row for row in runs if row.get("status") in active_statuses), None)
    latest_run = runs[0] if runs else None
    last_delivered = (delivery_state or {}).get("last_delivered") or {}

    reporting_run = next((row for row in runs if current_run_id and str(row.get("id")) == str(current_run_id)), None)
    if reporting_run and reporting_run.get("status") in active_statuses:
        workflow_state = "in_progress"
        workflow_detail = f"Run {current_run_id} was generating this report. Its final conclusion was pending at render time"
    elif active_run:
        workflow_state = "in_progress" if active_run.get("status") == "in_progress" else "queued"
        workflow_detail = f"Workflow run {active_run.get('id')} is currently {active_run.get('status')}"
    elif latest_run and latest_run.get("conclusion") in {"failure", "timed_out", "cancelled"}:
        workflow_state = "failed"
        workflow_detail = f"Latest workflow run {latest_run.get('id')} ended with {latest_run.get('conclusion')}"
    else:
        slot_id, target_local = scheduled_delivery_slot(now_utc)
        if slot_id and target_local:
            target_utc = target_local.astimezone(timezone.utc)
            if now_utc - target_utc > timedelta(minutes=20) and runs:
                dispatched_for_slot = any(
                    timestamp(row["created_at"].replace("Z", "+00:00")) >= target_utc - timedelta(minutes=10)
                    for row in runs if row.get("created_at")
                )
                if not dispatched_for_slot:
                    workflow_state = "undispatched"
                    workflow_detail = f"No workflow run dispatched for scheduled slot {slot_id}"

    no_new_snapshot = False
    latest = bundle.get("latest") or {}
    if latest and last_delivered:
        same_snapshot = (
            latest.get("collected_at") == last_delivered.get("collected_at")
            and latest.get("collection_run_id") == last_delivered.get("collection_run_id")
        )
        if workflow_state == "healthy" and latest_run and latest_run.get("conclusion") == "success" and same_snapshot:
            no_new_snapshot = True
            workflow_state = "succeeded_no_new_snapshot"
            workflow_detail = "Latest run succeeded without writing a newer Workshop snapshot"

    if not bundle.get("valid"):
        data_state = "invalid"
        data_label = "Validation failed"
    elif bundle.get("direct_stale"):
        data_state = "stale"
        data_label = "Stale Workshop/repack collection (>2h)"
    elif bundle.get("server_stale"):
        data_state = "stale_server"
        data_label = "Fresh direct/repack; server snapshot stale or unavailable (>4h)"
    elif bundle.get("server_older_than_direct"):
        data_state = "fresh_direct_older_server"
        data_label = "Fresh direct/repack with older valid server snapshot (<4h)"
    else:
        data_state = "fresh_all"
        data_label = "Fresh direct, repack, and server snapshots"

    primary = workflow_state if workflow_state in {"queued", "failed", "undispatched", "succeeded_no_new_snapshot"} else data_state
    return {
        "primary_status": primary,
        "dataset_status": data_state,
        "dataset_label": data_label,
        "workflow_status": workflow_state,
        "workflow_detail": workflow_detail,
        "no_new_snapshot": no_new_snapshot,
        "direct_stale": bundle.get("direct_stale"),
        "server_stale": bundle.get("server_stale"),
        "server_older_than_direct": bundle.get("server_older_than_direct"),
    }


def load_delivery_state(path):
    state = _read_optional_json(Path(path))
    if not state:
        return {"schema_version": 1, "last_delivered": None, "history": []}
    return state


def save_delivery_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    scratch.replace(path)


def _baseline_for_gating(bundle, delivery_state):
    """Select comparison baseline: last_delivered first, else 12h summary window, else nearest earlier frame."""
    frames = bundle["frames"]
    current = frames[-1]
    last_delivered = (delivery_state or {}).get("last_delivered")
    if last_delivered and last_delivered.get("collected_at"):
        ref_stamp = last_delivered["collected_at"]
        ref_when = timestamp(ref_stamp)
        match = next((f for f in frames if utc_stamp(f.when) == ref_stamp), None)
        if match is None and last_delivered.get("items_by_id") and last_delivered.get("totals"):
            match = Observation(ref_when, last_delivered["items_by_id"], last_delivered["totals"])
        if match is not None:
            return {
                "source": f"last_delivered ({ref_stamp})",
                "reference_at": ref_stamp,
                "frame": match,
                "last_delivered": last_delivered,
            }

    changes = (bundle.get("summary") or {}).get("changes") or {}
    twelve_hour = changes.get("12h")
    if twelve_hour and twelve_hour.get("reference_at"):
        ref_stamp = twelve_hour["reference_at"]
        match = next((f for f in frames if utc_stamp(f.when) == ref_stamp), None)
        if match is not None:
            return {"source": f"verified_12h ({ref_stamp})", "reference_at": ref_stamp, "frame": match, "last_delivered": None}

    if len(frames) > 1:
        target = current.when - timedelta(hours=12)
        earlier = [f for f in frames[:-1]]
        nearest = min(earlier, key=lambda f: abs((f.when - target).total_seconds()))
        hours = round((current.when - nearest.when).total_seconds() / 3600, 1)
        ref_stamp = utc_stamp(nearest.when)
        return {
            "source": f"nearest_earlier ({ref_stamp}, ~{hours}h)",
            "reference_at": ref_stamp,
            "frame": nearest,
            "last_delivered": None,
        }
    return {"source": "first_snapshot", "reference_at": None, "frame": None, "last_delivered": None}


def evaluate_notification(bundle, delivery_state, mode, now_utc):
    """Decide whether to notify based on scheduled 10AM/10PM gating vs manual dispatch and change rules."""
    slot_id, _ = scheduled_delivery_slot(now_utc)
    if not bundle.get("valid"):
        return {
            "send": False,
            "render": mode != "scheduled",
            "mode": mode,
            "slot_id": slot_id,
            "reason": "invalid_or_incomplete_totals",
            "triggers": [],
            "baseline_source": None,
        }

    baseline = _baseline_for_gating(bundle, delivery_state)
    frames = bundle["frames"]
    current = frames[-1]
    latest = bundle["latest"]
    summary = bundle["summary"]
    last_delivered = (delivery_state or {}).get("last_delivered") or {}

    if mode in {"manual", "full_report", "report_only"}:
        return {
            "send": True,
            "render": True,
            "mode": mode,
            "slot_id": slot_id,
            "reason": "manual_dispatch_always_reports",
            "triggers": ["manual_dispatch"],
            "baseline_source": baseline["source"],
            "comparison": compare(current, baseline["frame"], first_seen(frames)) if baseline["frame"] else None,
        }

    # Scheduled / auto rules
    if mode == "collect_only":
        return {"send": False, "render": True, "mode": mode, "slot_id": slot_id, "reason": "collect_only_mode", "triggers": [], "baseline_source": baseline["source"]}
    if bundle.get("direct_stale"):
        return {"send": False, "render": True, "mode": mode, "slot_id": slot_id, "reason": "stale_workshop_snapshot", "triggers": [], "baseline_source": baseline["source"]}
    if not slot_id:
        return {"send": False, "render": True, "mode": mode, "slot_id": None, "reason": "outside_scheduled_window", "triggers": [], "baseline_source": baseline["source"]}
    if last_delivered.get("scheduled_slot_id") == slot_id:
        return {"send": False, "render": True, "mode": mode, "slot_id": slot_id, "reason": "duplicate_scheduled_slot", "triggers": [], "baseline_source": baseline["source"]}
    if (last_delivered.get("collected_at") == latest.get("collected_at")
            and last_delivered.get("collection_run_id") == latest.get("collection_run_id")):
        return {"send": False, "render": True, "mode": mode, "slot_id": slot_id, "reason": "duplicate_snapshot", "triggers": [], "baseline_source": baseline["source"]}

    ref_frame = baseline["frame"]
    if ref_frame is None:
        return {
            "send": True, "render": True, "mode": mode, "slot_id": slot_id,
            "reason": "initial_verified_snapshot", "triggers": ["initial_verified_snapshot"],
            "baseline_source": baseline["source"], "comparison": None,
        }

    comp = compare(current, ref_frame, first_seen(frames))
    triggers = []
    if comp["net"]["subscribers"] != 0 or any(d["subscribers"] != 0 for d in comp["per_mod"].values()):
        triggers.append("subscriber_delta")
    if comp["net"]["favorites"] != 0 or any(d["favorites"] != 0 for d in comp["per_mod"].values()):
        triggers.append("favorite_delta")
    if comp["net"]["visitors"] >= VISITOR_NOTIFY_THRESHOLD or any(d["visitors"] >= VISITOR_NOTIFY_THRESHOLD for d in comp["per_mod"].values()):
        triggers.append("visitor_threshold_ge_5")
    if comp["added_ids"]:
        triggers.append("new_original_listing")

    ref_when = timestamp(baseline["reference_at"])
    # Version update or peak or milestone strictly after baseline timestamp
    for event in summary.get("events", []):
        if event.get("type") == "Version update" and event.get("at") and timestamp(event["at"]) > ref_when:
            triggers.append("version_update")
            break
    for item_id, row in current.items.items():
        old_row = ref_frame.items.get(item_id)
        old_peak = old_row.get("subscriber_peak", old_row.get("subscribers", 0)) if old_row else 0
        if row["subscribers"] > old_peak and row["subscribers"] >= row.get("subscriber_peak", row["subscribers"]):
            if old_row is not None and row["subscribers"] > old_row["subscribers"]:
                triggers.append("new_subscriber_peak")
                break
    goals = summary.get("milestones", {})
    for goal in [goals.get("individual"), *(goals.get("portfolio") or [])]:
        if goal and goal.get("first_observed_at") and timestamp(goal["first_observed_at"]) > ref_when:
            triggers.append("new_milestone")
            break

    current_repack_ids = sorted(row["id"] for row in (bundle.get("repack_latest") or {}).get("packs", []))
    if last_delivered and "confirmed_repack_ids" in last_delivered:
        prev_repack_ids = sorted(last_delivered.get("confirmed_repack_ids") or [])
        if set(current_repack_ids) - set(prev_repack_ids):
            triggers.append("new_confirmed_repack")

    srv = bundle.get("server_latest")
    if srv and last_delivered and srv.get("collected_at") != last_delivered.get("server_collected_at"):
        srv_metrics = srv.get("metrics") or {}
        if srv_metrics.get("either") != last_delivered.get("server_either") or (srv.get("changes", {}).get("added_installations") or []):
            triggers.append("server_adoption_change")

    cols = bundle.get("collections")
    if cols and last_delivered and cols.get("collected_at") and "collection_adoption_ids" in last_delivered:
        curr_col_ids = sorted(row["id"] for row in cols.get("collections", []) if row.get("matched_original_ids"))
        prev_col_ids = sorted(last_delivered.get("collection_adoption_ids") or [])
        if curr_col_ids != prev_col_ids:
            triggers.append("collection_adoption_change")

    if not triggers:
        return {
            "send": False,
            "render": True,
            "mode": mode,
            "slot_id": slot_id,
            "reason": "unchanged_or_trivial_visitor_delta",
            "triggers": [],
            "baseline_source": baseline["source"],
            "comparison": comp,
        }

    return {
        "send": True,
        "render": True,
        "mode": mode,
        "slot_id": slot_id,
        "reason": "verified_trigger_matched",
        "triggers": list(dict.fromkeys(triggers)),
        "baseline_source": baseline["source"],
        "comparison": comp,
    }
