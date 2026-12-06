import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

CREATOR = "76561198255759143"
APP_ID = 221100
TIMEZONE = "America/St_Johns"
DETAILS_URL = (
    "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
)
DETAILS_BATCH_SIZE = 50
PROFILE_URL = f"https://steamcommunity.com/profiles/{CREATOR}/myworkshopfiles/"
VERIFIED_NAMES = {
    "3818579618": "BRP",
    "3842230025": "MTVM50",
    "3842450523": "MTVM408",
    "3842661346": "MTVM308",
    "3842684301": "MTVM Attachments",
    "3843276988": "MTVM Ammo",
    "3843587482": "MTVM338",
    "3843872999": "MTVM300PRC",
    "3845419659": "MTVM300WM",
    "3845419090": "MTVM3006",
    "3846225397": "MTVM Bevs",
}
COUNTS = {
    "subscribers": "subscriptions",
    "visitors": "views",
    "favorites": "favorited",
}
WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}
MAX_REFERENCE_AGE = timedelta(hours=2)
PAGE_RANGE = re.compile(
    r"\s*Showing\s+([\d,]+)\s*[\u002D\u2013]\s*([\d,]+)\s+of\s+([\d,]+)\s+entr(?:y|ies)\s*"
)


def count(value, field_name):
    if type(value) is not int or value < 0:
        raise ValueError(f"Missing or invalid {field_name}")
    return value


def difference(current, previous):
    return {key: current[key] - previous[key] for key in COUNTS}


def sums(items):
    result = dict.fromkeys(COUNTS, 0)
    for item in items:
        for key in COUNTS:
            result[key] += item[key]
    return result


def ratio(subscribers, visitors):
    return round(subscribers / visitors * 100, 1) if visitors else None


def utc_stamp(when):
    return when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def timestamp(value):
    when = datetime.fromisoformat(value)
    if when.utcoffset() is None:
        raise ValueError("Historical timestamp has no timezone")
    return when.astimezone(timezone.utc)


def hourly_slot(when):
    # Newfoundland's UTC offset has a 30-minute component year round.
    offset = timedelta(minutes=45)
    return (when - offset).replace(minute=0, second=0, microsecond=0) + offset


def valid_id(item_id):
    return re.fullmatch(r"[1-9][0-9]{0,19}", item_id) is not None


def read_steam(url, data=None):
    headers = {"User-Agent": "MTVM-Workshop-Tracker/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(url, data=data, headers=headers)
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


class WorkshopPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.item_ids = []
        self.paging_text = []
        self.items_depth = 0
        self.paging_depth = 0

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        classes = (attributes.get("class") or "").split()
        if tag == "div":
            if self.items_depth or "workshopBrowseItems" in classes:
                self.items_depth += 1
            if self.paging_depth or "workshopBrowsePagingInfo" in classes:
                self.paging_depth += 1
        if tag == "a" and self.items_depth and "ugc" in classes:
            item_id = attributes.get("data-publishedfileid") or ""
            if attributes.get("data-appid") != str(APP_ID) or not valid_id(item_id):
                raise ValueError("Unexpected Steam Workshop item card")
            self.item_ids.append(item_id)

    def handle_endtag(self, tag):
        if tag == "div":
            self.items_depth = max(0, self.items_depth - 1)
            self.paging_depth = max(0, self.paging_depth - 1)

    def handle_data(self, data):
        if self.paging_depth:
            self.paging_text.append(data)


def discover_ids(page_size=30):
    ids = set()
    total = None
    page_number = 1
    while True:
        query = urlencode({
            "appid": APP_ID,
            "browsefilter": "myfiles",
            "browsesort": "myfiles",
            "numperpage": page_size,
            "p": page_number,
            "l": "english",
        })
        page = WorkshopPage()
        page.feed(read_steam(f"{PROFILE_URL}?{query}").decode("utf-8"))
        page.close()
        reported_range = PAGE_RANGE.fullmatch("".join(page.paging_text))
        if not reported_range:
            raise ValueError("Steam did not return a recognizable Workshop page")
        first, last, reported_total = (
            int(value.replace(",", "")) for value in reported_range.groups()
        )
        if total is None:
            total = reported_total
        if (
            reported_total != total
            or first != (page_number - 1) * page_size + 1
            or last != min(page_number * page_size, total)
            or len(page.item_ids) != last - first + 1
            or len(set(page.item_ids)) != len(page.item_ids)
            or ids.intersection(page.item_ids)
        ):
            raise ValueError("Steam Workshop pagination returned an inconsistent page")
        ids.update(page.item_ids)
        if last == total:
            return ids
        page_number += 1


def fetch_details(item_ids):
    all_details = {}
    for start in range(0, len(item_ids), DETAILS_BATCH_SIZE):
        batch = item_ids[start:start + DETAILS_BATCH_SIZE]
        payload = {"itemcount": len(batch)}
        for index, item_id in enumerate(batch):
            payload[f"publishedfileids[{index}]"] = item_id
        response = json.loads(read_steam(DETAILS_URL, urlencode(payload).encode()))["response"]
        details = response["publishedfiledetails"]
        if not isinstance(details, list) or response.get("result", 1) != 1:
            raise ValueError("Invalid Steam Workshop details response")
        by_id = {str(item["publishedfileid"]): item for item in details}
        if len(details) != len(batch) or set(by_id) != set(batch):
            raise ValueError("Missing, duplicate, or unexpected Workshop IDs in API response")
        all_details.update(by_id)
    return all_details


@dataclass
class History:
    previous: dict = field(default_factory=dict)
    last_items: dict = field(default_factory=dict)
    first_seen: dict = field(default_factory=dict)
    peaks: dict = field(default_factory=dict)
    references: dict = field(default_factory=dict)
    portfolio_peak: int = 0
    run_already_saved: bool = False


def load_history(data, baseline, now, run_id):
    state = History()
    targets = {name: now - age for name, age in WINDOWS.items()}
    previous_time = None

    def record(frame):
        nonlocal previous_time
        when = timestamp(frame["collected_at"])
        if previous_time is not None and when <= previous_time:
            raise ValueError("History timestamps must increase")
        previous_time = when
        if frame.get("creator_steamid", CREATOR) != CREATOR:
            raise ValueError("History contains a different Workshop creator")
        listed_ids = set()
        for row in frame["items"]:
            item_id = row["id"]
            if not valid_id(item_id) or item_id in listed_ids:
                raise ValueError("Invalid or duplicate Workshop ID in history")
            listed_ids.add(item_id)
            for key in COUNTS:
                count(row[key], key)
            state.first_seen.setdefault(item_id, (frame["collected_at"], row))
            state.last_items[item_id] = row
            state.peaks[item_id] = max(
                state.peaks.get(item_id, 0),
                row["subscribers"],
                count(row.get("subscriber_peak", row["subscribers"]), "subscriber_peak"),
            )
        state.portfolio_peak = max(
            state.portfolio_peak, sum(row["subscribers"] for row in frame["items"])
        )
        for name, target in targets.items():
            if target - MAX_REFERENCE_AGE <= when <= target:
                state.references[name] = frame
        state.previous = frame
        if run_id and frame.get("collection_run_id") == run_id:
            state.run_already_saved = True

    record(baseline)
    with (data / "history.jsonl").open(encoding="utf-8") as source:
        for index, line in enumerate(source):
            frame = json.loads(line)
            if index != 0 or frame != baseline:
                record(frame)
    return state


def collect_items(details, history, known_ids, collected_at):
    items = []
    excluded_ids = []
    renamed_items = []
    for item_id, detail in details.items():
        if type(detail.get("result")) is not int or detail["result"] != 1:
            raise ValueError(f"Steam marked Workshop item {item_id} unavailable")
        creator = str(detail.get("creator", ""))
        app_id = str(detail.get("consumer_app_id", ""))
        if not valid_id(creator) or not valid_id(app_id):
            raise ValueError(f"Steam omitted the creator or game for {item_id}")
        if (
            creator != CREATOR
            or app_id != str(APP_ID)
            or detail.get("visibility", 0) != 0
            or detail.get("file_type", detail.get("filetype", 0)) != 0
            or detail.get("banned", False)
        ):
            if item_id in known_ids:
                raise ValueError(f"Tracked item {item_id} failed its Steam scope check")
            excluded_ids.append(item_id)
            continue

        title = detail.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"Steam omitted the title for {item_id}")
        stats = {
            key: count(detail.get(steam_key), f"{steam_key} for {item_id}")
            for key, steam_key in COUNTS.items()
        }
        previous = history.last_items.get(item_id)
        if previous and stats["visitors"] < previous["visitors"]:
            raise ValueError(f"Steam returned a lower cumulative visitor count for {item_id}")
        if previous and previous.get("title", title) != title:
            renamed_items.append({
                "id": item_id,
                "previous_title": previous["title"],
                "title": title,
            })
        deltas = difference(stats, previous) if previous else dict.fromkeys(COUNTS)
        row = {
            "name": VERIFIED_NAMES.get(item_id, title),
            "id": item_id,
            "title": title,
            "tags": [entry["tag"] for entry in detail.get("tags") or []
                     if isinstance(entry, dict) and isinstance(entry.get("tag"), str)],
            **stats,
            "conversion_pct": ratio(stats["subscribers"], stats["visitors"]),
            "subscriber_peak": max(stats["subscribers"], history.peaks.get(item_id, 0)),
            **{f"delta_{key}": value for key, value in deltas.items()},
            "first_seen_at": history.first_seen[item_id][0] if previous else collected_at,
            "is_new": previous is None,
        }
        for source_key, row_key in (("time_created", "published_at"), ("time_updated", "steam_updated_at")):
            value = detail.get(source_key)
            if type(value) is int and 0 < value < 2 ** 32:
                row[row_key] = utc_stamp(datetime.fromtimestamp(value, timezone.utc))
        items.append(row)
    items.sort(key=lambda row: -row["visitors"])
    return items, excluded_ids, renamed_items


def add_growth(items, history):
    references = {"previous": history.previous, **history.references}
    current = {row["id"]: row for row in items}
    totals_now = sums(items)
    result = dict.fromkeys(("previous", *WINDOWS))
    for name, frame in references.items():
        old = {row["id"]: row for row in frame["items"]}
        matched_ids = current.keys() & old.keys()
        added_ids = [item_id for item_id in current if item_id not in old]
        added_initial = sums(
            history.first_seen[item_id][1] if item_id in history.first_seen else current[item_id]
            for item_id in added_ids
        )
        result[name] = {
            "reference_collected_at": frame["collected_at"],
            "comparable_items": len(matched_ids),
            "comparable_delta": difference(
                sums(current[item_id] for item_id in matched_ids),
                sums(old[item_id] for item_id in matched_ids),
            ),
            "new_item_ids": added_ids,
            "new_item_initial_counts": added_initial,
            "new_item_change_since_first_seen": difference(
                sums(current[item_id] for item_id in added_ids), added_initial
            ),
            "total_delta": difference(totals_now, sums(old.values())),
        }
        if name in WINDOWS:
            for item_id in matched_ids:
                current[item_id]["changes"][name] = difference(current[item_id], old[item_id])
    return result


def progress(target, current, peak):
    return {
        "target": target,
        "current": current,
        "remaining": max(0, target - current),
        "completion_pct": min(100.0, round(current / target * 100, 1)),
        "peak": peak,
        "ever_reached": peak >= target,
    }


def milestones(items, subscribers, historical_portfolio_peak):
    ranked = sorted(items, key=lambda row: -row["subscribers"])
    lead = ranked[0]
    ranks = {row["id"]: rank for rank, row in enumerate(ranked[:3], start=1)}
    return {
        "individual_100": {
            **progress(100, lead["subscribers"], max(row["subscriber_peak"] for row in items)),
            "leader_id": lead["id"],
            "leaders": [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "subscriber_rank": ranks[row["id"]],
                    **progress(100, row["subscribers"], row["subscriber_peak"]),
                }
                for row in items if row["id"] in ranks
            ],
        },
        "portfolio": {
            str(target): progress(target, subscribers, max(subscribers, historical_portfolio_peak))
            for target in (300, 500, 1000)
        },
    }


def history_row(row):
    return {key: value for key, value in row.items() if key not in ("changes", "initial_counts")}


def save_snapshot(data, snapshot):
    # Retain the legacy history fields and omit redundant rolling reports.
    record = {
        key: value
        for key, value in snapshot.items()
        if key not in ("portfolio_changes", "milestones", "renamed_items")
    }
    record["items"] = [history_row(row) for row in snapshot["items"]]
    line = json.dumps(record, separators=(",", ":")).encode("utf-8") + b"\n"
    latest = json.dumps(snapshot, indent=2) + "\n"
    temp = data / "latest.json.tmp"
    temp.write_text(latest, encoding="utf-8", newline="\n")
    with (data / "history.jsonl").open("a+b") as log:
        if log.seek(0, os.SEEK_END):
            log.seek(-1, os.SEEK_END)
            if log.read(1) != b"\n":
                log.write(b"\n")
        log.write(line)
    temp.replace(data / "latest.json")


def collection_history(data, latest, now, run_id):
    baseline = json.loads((data / "baseline.json").read_text(encoding="utf-8"))
    history = load_history(data, baseline, now, run_id)
    if (
        history.previous["collected_at"] != latest["collected_at"]
        or history.previous["totals"] != latest["totals"]
        or history.previous["items"] != [history_row(row) for row in latest["items"]]
    ):
        raise ValueError("Latest snapshot and history do not agree")
    return history


def discover_collection_ids(history):
    known_ids = VERIFIED_NAMES.keys() | history.last_items.keys()
    try:
        discovered_ids = discover_ids()
    except (OSError, ValueError) as error:
        discovered_ids = set()
        discovery = {"status": "fallback", "reason": f"{type(error).__name__}: {error}"}
    else:
        discovery = {
            "status": "ok",
            "listed_items": len(discovered_ids),
            "unlisted_tracked_ids": sorted(known_ids - discovered_ids),
        }

    return known_ids, known_ids | discovered_ids, discovery


def build_snapshot(details, history, known_ids, discovery, now, slot, run_id, trigger):
    collected_at = utc_stamp(now)
    items, excluded_ids, renamed_items = collect_items(
        details, history, known_ids, collected_at
    )
    discovery["excluded_candidate_ids"] = excluded_ids
    for row in items:
        row["changes"] = dict.fromkeys(WINDOWS)
        first_row = history.first_seen.get(row["id"], (collected_at, row))[1]
        row["initial_counts"] = {key: first_row[key] for key in COUNTS}
    portfolio = add_growth(items, history)
    combined = sums(items)
    combined["conversion_pct"] = ratio(combined["subscribers"], combined["visitors"])
    leader = max(items, key=lambda row: row["subscribers"])

    return {
        "collected_at": collected_at,
        "collected_at_local": now.astimezone(ZoneInfo(TIMEZONE)).isoformat(),
        "reporting_timezone": TIMEZONE,
        "source": "Steam Workshop API",
        "creator_steamid": CREATOR,
        "app_id": APP_ID,
        "collection_slot": utc_stamp(slot),
        "collection_trigger": trigger,
        "collection_run_id": run_id,
        "discovery": discovery,
        "items": items,
        "totals": combined,
        "goals": {
            "individual_target": 100,
            "leading_mod": leader["name"],
            "individual_current": leader["subscribers"],
            "combined_target": 1000,
            "combined_current": combined["subscribers"],
        },
        "portfolio_changes": portfolio,
        "milestones": milestones(items, combined["subscribers"], history.portfolio_peak),
        "new_items": [row["id"] for row in items if row["is_new"]],
        "renamed_items": renamed_items,
    }

def collect(data, now, run_id=None, trigger="manual"):
    latest = json.loads((data / "latest.json").read_text(encoding="utf-8"))
    slot = hourly_slot(now)
    latest_time = timestamp(latest["collected_at"])
    if latest_time > now:
        raise ValueError("Latest snapshot is dated in the future")
    if latest.get("source") == "Steam Workshop API" and hourly_slot(latest_time) == slot:
        print(f"Collection already saved for slot {utc_stamp(slot)}")
        return None

    history = collection_history(data, latest, now, run_id)
    if history.run_already_saved:
        print(f"Collection already saved for workflow run {run_id}")
        return None

    known_ids, item_ids, discovery = discover_collection_ids(history)
    details = fetch_details(sorted(item_ids))
    snapshot = build_snapshot(details, history, known_ids, discovery, now, slot, run_id, trigger)
    save_snapshot(data, snapshot)
    print(json.dumps({
        "creator_steamid": CREATOR,
        "app_id": APP_ID,
        "item_count": len(snapshot["items"]),
        "discovery": discovery,
        "new_items": snapshot["new_items"],
        "totals": snapshot["totals"],
    }))
    return snapshot


if __name__ == "__main__":
    try:
        collect(
            Path(__file__).resolve().parents[1] / "data",
            datetime.now(timezone.utc),
            os.environ.get("GITHUB_RUN_ID"),
            os.environ.get("GITHUB_EVENT_NAME", "manual"),
        )
    except (OSError, KeyError, ValueError, TypeError) as error:
        sys.exit(f"Collection rejected: {error}")
