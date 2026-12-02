"""Tracker D: Track third-party Steam Workshop collections referencing original MTVM mods."""
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

if __package__:
    from .collect_workshop import APP_ID, CREATOR, DETAILS_BATCH_SIZE, TIMEZONE, fetch_details, read_steam, utc_stamp, valid_id
else:
    from collect_workshop import APP_ID, CREATOR, DETAILS_BATCH_SIZE, TIMEZONE, fetch_details, read_steam, utc_stamp, valid_id

COLLECTION_DETAILS_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetCollectionDetails/v1/"
ITEM_PAGE_URL = "https://steamcommunity.com/sharedfiles/filedetails/?id="
SEED_COLLECTION_IDS = ("3846433675",)
COLLECTION_FRESH_FOR = timedelta(hours=6)
COLLECTION_LINK = re.compile(r"sharedfiles/filedetails/\?id=([1-9][0-9]{0,19})[^>]*>[^<]*</a>")
SEARCH_COLLECTION_LINK = re.compile(r'class="ugc"[^>]*data-publishedfileid="([1-9][0-9]{0,19})"')
COLLECTIONS_TAB_LINK = re.compile(r"/sharedfiles/filedetails/\?id=([1-9][0-9]{0,19})")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    scratch.replace(path)


def fetch_collection_details(collection_ids, *, read_fn=read_steam):
    """Query Steam ISteamRemoteStorage/GetCollectionDetails/v1/ for child Workshop IDs."""
    ids = sorted({cid for cid in collection_ids if valid_id(str(cid))})
    if not ids:
        return {}
    results = {}
    for start in range(0, len(ids), DETAILS_BATCH_SIZE):
        batch = ids[start:start + DETAILS_BATCH_SIZE]
        form = [("collectioncount", str(len(batch)))]
        form.extend((f"publishedfileids[{idx}]", item_id) for idx, item_id in enumerate(batch))
        payload = json.loads(read_fn(COLLECTION_DETAILS_URL, urlencode(form).encode("utf-8")).decode("utf-8"))
        for row in payload.get("response", {}).get("collectiondetails", []):
            cid = str(row.get("publishedfileid", ""))
            if not valid_id(cid):
                continue
            children = []
            for child in row.get("children", []):
                child_id = str(child.get("publishedfileid", ""))
                if valid_id(child_id):
                    children.append(child_id)
            results[cid] = {
                "id": cid,
                "result": row.get("result"),
                "child_ids": list(dict.fromkeys(children)),
            }
    return results


def discover_collections_for_originals(original_ids, *, read_fn=read_steam):
    """Discover third-party collections via Steam item 'In Collections' links, isolated from failure."""
    discovered = set()
    errors = []
    # Query Workshop collection search by DayZ app as a polite supplemental check, plus item pages.
    for item_id in sorted(original_ids):
        url = f"https://steamcommunity.com/workshop/browse/?appid={APP_ID}&browsesort=trend&section=collections&searchtext={item_id}"
        try:
            html = read_fn(url).decode("utf-8", errors="ignore")
        except (OSError, ValueError, URLError) as exc:
            errors.append(f"{item_id}: {exc}")
            continue
        for match in SEARCH_COLLECTION_LINK.findall(html):
            if valid_id(match) and match not in original_ids:
                discovered.add(match)
    return discovered, errors


def build_collections_snapshot(originals, candidate_collection_ids, details_by_id, collection_trees, now_utc, discovery_status):
    """Compile verified Tracker D collection metrics strictly separate from repacks/subscriptions."""
    local_tz = ZoneInfo(TIMEZONE)
    records = []
    by_original = {item_id: [] for item_id in originals}
    for cid in sorted(candidate_collection_ids):
        detail = details_by_id.get(cid)
        tree = collection_trees.get(cid)
        if not detail or not tree or detail.get("result") != 1 or tree.get("result") != 1:
            continue
        if str(detail.get("consumer_app_id")) != str(APP_ID):
            continue
        creator = str(detail.get("creator", "")) or None
        child_ids = tree.get("child_ids", [])
        matched_ids = sorted(item_id for item_id in child_ids if item_id in originals)
        matched_names = [originals[item_id] for item_id in matched_ids]
        # Keep manually seeded collections even if Steam hides children transiently, and keep any reverse match.
        if cid not in SEED_COLLECTION_IDS and not matched_ids:
            continue
        for item_id in matched_ids:
            by_original[item_id].append(cid)
        records.append({
            "id": cid,
            "title": detail.get("title") or f"Collection {cid}",
            "creator": creator,
            "own_creator": creator == CREATOR,
            "app_id": APP_ID,
            "item_count": len(child_ids),
            "child_ids": child_ids,
            "matched_original_ids": matched_ids,
            "matched_original_names": matched_names,
            "subscribers": detail.get("subscriptions"),
            "visitors": detail.get("views"),
            "favorites": detail.get("favorited"),
            "url": f"{ITEM_PAGE_URL}{cid}",
            "discovery_source": "manual_seed" if cid in SEED_COLLECTION_IDS else "reverse_lookup",
            "last_checked_at": utc_stamp(now_utc),
        })

    collected_at = utc_stamp(now_utc)
    represented = {cid for row in records if row["matched_original_ids"] for cid in row["matched_original_ids"]}
    return {
        "schema_version": 1,
        "tracked_collection_ids": sorted({*SEED_COLLECTION_IDS, *(row["id"] for row in records)}),
        "collected_at": collected_at,
        "collected_at_local": now_utc.astimezone(local_tz).isoformat(),
        "fresh_until": utc_stamp(now_utc + COLLECTION_FRESH_FOR),
        "provider_status": discovery_status,
        "totals": {
            "collection_count": len(records),
            "verified_mtvm_collections": sum(1 for row in records if row["matched_original_ids"]),
            "unique_original_mods_in_collections": len(represented),
        },
        "collections": records,
        "by_original_mod": {item_id: sorted(cids) for item_id, cids in by_original.items() if cids},
    }


def collect(
    root,
    now_utc,
    *,
    fetch_details_fn=fetch_details,
    fetch_collection_fn=fetch_collection_details,
    discover_fn=discover_collections_for_originals,
    enable_reverse_lookup=True,
):
    """Collect third-party collection data without allowing failures to block core pipeline."""
    data = root / "data"
    path = data / "collections.json"
    existing = read_json(path) if path.exists() else {}
    originals = (
        {row["id"]: row["name"] for row in read_json(data / "latest.json")["items"]}
        if (data / "latest.json").exists()
        else {}
    )
    seeded = set(SEED_COLLECTION_IDS) | {str(cid) for cid in existing.get("tracked_collection_ids", []) if valid_id(str(cid))}

    reverse_ids, lookup_errors = (discover_fn(originals) if enable_reverse_lookup and originals else (set(), []))
    all_ids = sorted(seeded | reverse_ids)
    api_errors = list(lookup_errors)

    try:
        details = fetch_details_fn(all_ids) if all_ids else {}
    except (OSError, ValueError, KeyError, URLError) as exc:
        details = {}
        api_errors.append(f"GetPublishedFileDetails: {exc}")

    try:
        trees = fetch_collection_fn(all_ids) if all_ids else {}
    except (OSError, ValueError, KeyError, URLError) as exc:
        trees = {}
        api_errors.append(f"GetCollectionDetails: {exc}")

    if not details or not trees:
        # Preserve last known collection dataset on transient Steam failure, updating attempt status.
        preserved = dict(existing) if existing else {"schema_version": 1, "collections": [], "totals": {}, "by_original_mod": {}}
        preserved["tracked_collection_ids"] = sorted(seeded)
        preserved["provider_status"] = {
            "status": "unavailable",
            "attempt_at": utc_stamp(now_utc),
            "errors": api_errors or ["Missing Steam collection details"],
        }
        write_json_atomic(path, preserved)
        return preserved

    status = {
        "status": "partial" if api_errors else "ok",
        "attempt_at": utc_stamp(now_utc),
        "reverse_discovered": len(reverse_ids),
        "errors": api_errors,
    }
    snapshot = build_collections_snapshot(originals, all_ids, details, trees, now_utc, status)
    write_json_atomic(path, snapshot)
    return snapshot


def main():
    root = Path(__file__).resolve().parents[1]
    try:
        result = collect(root, datetime.now(timezone.utc), enable_reverse_lookup=os.environ.get("TRACKER_COLLECTION_REVERSE", "1") == "1")
        print(json.dumps({
            "collection_count": result.get("totals", {}).get("collection_count", 0),
            "verified_mtvm_collections": result.get("totals", {}).get("verified_mtvm_collections", 0),
            "provider_status": result.get("provider_status"),
        }))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"::warning::Collection tracker degraded safely: {exc}")


if __name__ == "__main__":
    main()
