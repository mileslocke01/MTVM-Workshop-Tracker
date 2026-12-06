"""Track verified DayZ Workshop inventory matches independently of subscriptions."""
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

from . import dayzmetrics
from .collect_repacks import read_json
from .collect_workshop import TIMEZONE, timestamp, utc_stamp
from .server_sources import (
    BEANS, DAYZ_METRICS, DZSA, DZSA_FEED, SOURCE_PRIORITY, fetch_dzsa, game_endpoint,
    inventory, lookup_urls, parse_dzsa, public_ip, workshop_id,
)
from .render_servers import json_text, render_reports

FRESH_FOR = timedelta(hours=4)
CANDIDATE = re.compile(r"\b(weapon[s]?|rifle[s]?|guns?|gunpack|assets?|modpack|server[ _-]?pack|community[ _-]?pack|repack|custom[ _-]?pack)\b", re.I)
DELTAS = ("direct", "indirect", "either", "both", "population", "capacity")


def utc_now():
    return datetime.now(timezone.utc)


def read_if_present(path, fallback):
    return read_json(path) if path.exists() else fallback


def tracked_workshop(data):
    originals = {}
    for row in read_json(data / "latest.json")["items"]:
        item_id = workshop_id(row["id"])
        if not item_id or item_id in originals:
            raise ValueError("Invalid or duplicate original Workshop ID")
        originals[item_id] = row["name"]
    packs = {}
    for row in read_json(data / "repack_registry.json")["packs"]:
        item_id = workshop_id(row["id"])
        if not item_id or item_id in originals or item_id in packs:
            raise ValueError("Invalid or duplicate confirmed repack ID")
        if not row["original_ids"] or not set(row["original_ids"]).issubset(originals):
            raise ValueError(f"Unknown original in confirmed repack {item_id}")
        packs[item_id] = row
    return originals, packs


def server_key(row):
    endpoint = game_endpoint(public_ip(row.get("ip")), row.get("game_port"))
    source_id = row.get("source_id")
    if endpoint:
        return endpoint
    # Source IDs are stable within a provider only.
    return f"{row['source']}:{source_id}" if isinstance(source_id, str) and source_id else None


def normalize(row):
    key = server_key(row)
    if not key:
        raise ValueError("Server inventory has no stable identifier")
    timestamp(row["retrieved_at"])
    mods, complete = inventory(row.get("mods"))
    return {
        **row,
        "key": key,
        "mods": mods,
        "inventory_complete": complete and row.get("inventory_complete") is True,
    }


def merge_observations(observations):
    sources = defaultdict(list)
    for row in observations:
        row = normalize(row)
        sources[row["key"]].append(row)
    merged = {}
    for key, evidence in sources.items():
        # Stable endpoint joins take precedence over names. Keep all source evidence.
        evidence.sort(key=lambda row: (
            row.get("online") is False, SOURCE_PRIORITY[row["source"]],
            -timestamp(row["retrieved_at"]).timestamp(),
        ))
        primary = evidence[0]
        live = [row for row in evidence if row.get("online") is not False]
        relevant = live or evidence
        visible = {}
        for row in reversed(relevant):
            visible.update((mod["id"], mod) for mod in row["mods"])
        complete_online = [row for row in live if row.get("online") is True and row["inventory_complete"]]
        values = {field: next((row.get(field) for row in relevant if row.get(field) is not None), None)
                  for field in ("name", "ip", "game_port", "query_port", "country", "map", "online",
                                "players", "max_players", "password", "perspective", "rank", "peak_players")}
        merged[key] = {
            **primary,
            **values,
            "mods": list(visible.values()),
            "inventory_complete": any(row["inventory_complete"] and set(visible) == {mod["id"] for mod in row["mods"]}
                                      for row in relevant),
            "removal_evidence": bool(complete_online),
            "evidence": evidence,
        }
    return merged


def update_registry(prior, observations, tracked_ids):
    changes = {
        "new_servers": [], "returning_servers": [], "added_installations": [], "removed_installations": [],
        "population_changes": [], "capacity_changes": [],
    }
    registry = {key: {**row, "observed_this_collection": False, "matched_this_collection": [],
                      "adoption_state": "historical" if row["installed_ids"] else "removed"}
                for key, row in prior.items()}
    for key, row in merge_observations(observations).items():
        old = prior.get(key)
        visible = {mod["id"] for mod in row["mods"]} & tracked_ids
        old_ids = set(old["installed_ids"]) & tracked_ids if old else set()
        if not old and not visible:
            continue
        observed_at = max((entry["retrieved_at"] for entry in row["evidence"]), key=timestamp)
        if old and timestamp(observed_at) < timestamp(old["latest_observed_at"]):
            continue
        # Never turn an offline listing, partial inventory, or absence from an index into a removal.
        installed = visible if row["removal_evidence"] else old_ids | visible
        if not old:
            changes["new_servers"].append(key)
        elif visible and (not old["observed_this_collection"] or
                          old.get("online") is False and row.get("online") is True or not old_ids):
            changes["returning_servers"].append(key)
        changes["added_installations"].extend({"server": key, "workshop_id": item_id}
                                              for item_id in sorted(visible - old_ids))
        changes["removed_installations"].extend({"server": key, "workshop_id": item_id}
                                                for item_id in sorted(old_ids - installed))
        if old and old.get("online") is not False and row.get("online") is not False:
            for field, change_key in (("players", "population_changes"), ("max_players", "capacity_changes")):
                before, after = old.get(field), row.get(field)
                if before is not None and after is not None and after != before:
                    changes[change_key].append({"server": key, "before": before, "after": after})
        saved_sources = dict((old or {}).get("provider_evidence", {}))
        for entry in (old or {}).get("evidence", []) + row["evidence"]:
            saved_sources[entry["source"]] = entry
        registry[key] = {
            **row,
            "provider_evidence": saved_sources,
            "first_observed_at": old["first_observed_at"] if old else observed_at,
            "latest_observed_at": observed_at,
            "observed_this_collection": True,
            "adoption_state": ("removed" if not installed else "historical" if not visible else
                               "online" if row.get("online") is True else
                               "offline" if row.get("online") is False else "unknown"),
            "matched_this_collection": sorted(visible),
            "installed_ids": sorted(installed),
        }
    return registry, changes


def report_numbers(registry, originals, packs, feed_available):
    direct, indirect, observed = set(), set(), set()
    population, capacity = [], []
    countries, maps, candidates = Counter(), Counter(), defaultdict(dict)
    by_mod = {item_id: (set(), set()) for item_id in originals}
    servers = []
    for key, row in sorted(registry.items()):
        active = set(row["installed_ids"])
        here_direct, here_packs = active & originals.keys(), active & packs.keys()
        if not here_direct and not here_packs:
            continue
        for item_id in here_direct:
            by_mod[item_id][0].add(key)
        for pack_id in here_packs:
            for original in packs[pack_id]["original_ids"]:
                by_mod[original][1].add(key)
        if here_direct:
            direct.add(key)
        if here_packs:
            indirect.add(key)
        if row["matched_this_collection"]:
            observed.add(key)
            if row["online"] is False:
                population.append(0)
            elif row.get("players") is not None:
                population.append(row["players"])
            if row.get("max_players") is not None:
                capacity.append(row["max_players"])
        countries[row.get("country") or "Unknown"] += 1
        maps[row.get("map") or "Unknown"] += 1
        for mod in row["mods"]:
            title = mod["title"]
            if mod["id"] not in originals and mod["id"] not in packs and isinstance(title, str) and CANDIDATE.search(title):
                candidates[mod["id"]][key] = title
        servers.append({
            **row,
            "matched_original_ids": sorted(here_direct),
            "matched_repack_ids": sorted(here_packs),
        })

    def total(values):
        return sum(values) if values else 0 if feed_available and not observed else None

    return {
        "metrics": {
            "direct": len(direct), "indirect": len(indirect), "either": len(direct | indirect),
            "both": len(direct & indirect), "matched_in_this_collection": len(observed),
            "last_known_only": len((direct | indirect) - observed),
            "online_confirmed": sum(row["key"] in observed and row["online"] is True for row in servers),
            "population": total(population), "population_reporting_servers": len(population),
            "capacity": total(capacity), "capacity_reporting_servers": len(capacity),
            "countries": dict(countries), "maps": dict(maps),
        },
        "mods": [
            {"id": item_id, "name": name, "direct": len(d), "indirect": len(i), "either": len(d | i)}
            for item_id, name in originals.items() for d, i in [by_mod[item_id]]
        ],
        "servers": servers,
        "repack_candidates": [
            {"id": item_id, "title": next(iter(rows.values())), "server_keys": sorted(rows),
             "workshop_url": f"https://steamcommunity.com/sharedfiles/filedetails/?id={item_id}",
             "basis": "Co-occurs in a matched server inventory and has a pack or asset keyword"}
            for item_id, rows in sorted(candidates.items(), key=lambda pair: (-len(pair[1]), pair[0]))
        ],
    }


def retry_at(header, when):
    if not header:
        return None
    try:
        if header.isdecimal():
            return utc_stamp(when + timedelta(seconds=int(header)))
        return utc_stamp(parsedate_to_datetime(header))
    except (TypeError, ValueError, OverflowError):
        return None


def history_deltas(history, current):
    now = timestamp(current["collected_at"])
    # Progress describes observed adoption across the same feed and tracked ID set.
    available = {"available", "partial"}
    comparable = []
    if current["sources"][DZSA]["status"] in available:
        comparable = [row for row in history if row.get("sources", {}).get(DZSA, {}).get("status") in available
                      and row["tracked_ids"] == current["tracked_ids"]]
    references = {"previous": history[-1] if comparable and comparable[-1] is history[-1] else None,
                  "all_time": comparable[0] if comparable else None}
    for key, age in (("24h", 24), ("7d", 168), ("30d", 720)):
        cutoff = now - timedelta(hours=age)
        references[key] = next((row for row in reversed(comparable)
                                if cutoff - FRESH_FOR <= timestamp(row["collected_at"]) <= cutoff), None)
    result = {}
    for key, prior in references.items():
        if prior is None:
            result[key] = None
            continue
        new, old = current["metrics"], prior["metrics"]
        fields = {metric: new[metric] - old[metric] if new[metric] is not None and old[metric] is not None else None
                  for metric in DELTAS}
        for category in ("countries", "maps"):
            labels = new[category].keys() | old[category].keys()
            fields[category] = {label: new[category].get(label, 0) - old[category].get(label, 0)
                                for label in sorted(labels) if new[category].get(label) != old[category].get(label)}
        result[key] = {"from": prior["collected_at"], **fields}
    return result


def reconcile_sources(prior, observations):
    # Resolve provider-only records through verified identifiers. A matching name
    # can flag ambiguity but cannot establish a shared endpoint.
    aliases = {}
    names = defaultdict(set)
    for key, row in prior.items():
        for entry in row.get("provider_evidence", {}).values():
            if entry.get("source_id"):
                aliases[(entry["source"], entry["source_id"])] = key
        for entry in row.get("evidence", [row]):
            if entry.get("source_id"):
                aliases[(entry["source"], entry["source_id"])] = key
        names[(row.get("name") or "").casefold()].add(key)
    for row in observations:
        endpoint = game_endpoint(row.get("ip"), row.get("game_port"))
        if endpoint:
            names[(row.get("name") or "").casefold()].add(endpoint)
    accepted, provisional = [], []
    for row in observations:
        key = server_key(row)
        old_key = aliases.get((row["source"], row.get("source_id")))
        if old_key and not game_endpoint(row.get("ip"), row.get("game_port")):
            old = prior[old_key]
            row = {**row, "ip": old.get("ip"), "game_port": old.get("game_port")}
            key = server_key(row)
        name = (row.get("name") or "").casefold()
        ambiguous = any(other.startswith(DAYZ_METRICS + ":") and other != key for other in names[name])
        if not key or (old_key and old_key != key) or ambiguous or (
                row["source"] == DAYZ_METRICS and not row.get("ip") and names[name] - {key}):
            provisional.append(row)
            continue
        names[name].add(key)
        accepted.append(row)
    return accepted, provisional


def collect(root, when, run_id, *, network=True, fresh=False):
    data = root / "data"
    path = data / "servers"
    prior = read_if_present(path / "registry.json", {})
    latest = read_if_present(path / "latest.json", {})
    originals, packs = tracked_workshop(data)
    tracked_ids = originals.keys() | packs.keys()
    evidence = read_json(path / "evidence.json")
    checks = evidence["public_inventory_observations"]
    attempt = read_if_present(path / "attempt.json", {})
    last_attempt = max(filter(None, (latest.get("feed_attempt_at"), attempt.get("feed_attempt_at"))), default=None)
    cadence = timedelta(hours=max(1, int(os.getenv("SERVERS_INTERVAL_HOURS", "2"))))
    if network and not fresh and last_attempt and when - timestamp(last_attempt) < cadence:
        return latest
    pause_until = attempt.get("retry_at") or latest.get("retry_at")
    if network and pause_until and when < timestamp(pause_until):
        return latest
    sources = {
        DAYZ_METRICS: {"status": "public_lookup_only", "source_url": "https://dayzmetrics.com/"},
        BEANS: {"status": "public_lookup_only", "source_url": "https://dayzbeanslauncher.com/metrics"},
        DZSA: {"status": "not_attempted", "source_url": DZSA_FEED},
    }
    observations = []
    for row in checks:
        if not latest or timestamp(row["retrieved_at"]) > timestamp(latest["collected_at"]):
            observations.append(row)
            provider = sources[row["source"]]
            provider.update(status="manual_inventory_match", retrieved_at=row["retrieved_at"])

    feed_available = False
    next_retry = None
    if network:
        last_attempt = utc_stamp(when)
        try:
            payload, retrieved_at = fetch_dzsa()
            rows, sources[DZSA] = parse_dzsa(payload, retrieved_at, tracked_ids, prior.keys())
            observations.extend(rows)
            feed_available = True
        except (OSError, ValueError, TypeError) as error:
            reason = f"HTTP {error.code}" if isinstance(error, HTTPError) else (
                str(error.reason) if isinstance(error, URLError) else str(error)
            )
            if isinstance(error, HTTPError) and error.code in (429, 503):
                next_retry = retry_at(error.headers.get("Retry-After") if error.headers else None, when)
            sources[DZSA].update(status="unavailable", reason=reason, retry_at=next_retry)
            print(f"::warning::DayZ server inventory feed unavailable. {reason}")

        titles = {r["id"]: r["title"] for r in read_json(data / "latest.json")["items"]}
        titles.update({key: pack["title"] for key, pack in packs.items()})
        try:
            rows, sources[DAYZ_METRICS] = dayzmetrics.discover(titles, prior)
            observations.extend(rows)
            next_retry = max(filter(None, (next_retry, sources[DAYZ_METRICS].get("retry_at"))), default=None)
        except (OSError, ValueError, KeyError) as error:
            sources[DAYZ_METRICS].update(status="unavailable", reason=str(error))

    observations, provisional = reconcile_sources(prior, observations)
    for screenshot in evidence.get("screenshot_observations", []):
        if isinstance(screenshot, dict) and screenshot.get("name"):
            provisional.append({**screenshot, "source": "Screenshot", "status": "provisional"})
    history_path = path / "history.jsonl"
    logged = history_path.read_text(encoding="utf-8") if history_path.exists() else ""
    history = [json.loads(line) for line in logged.splitlines() if line.strip()]
    if not observations and (not feed_available or prior):
        # Publish the coverage result without replacing the last verified inventory snapshot.
        render_reports(root / "reports", latest, history, sources, evidence["publisher_associations"], when,
                       originals, packs, combined_root=root / "reports")
        write_attempt(path, last_attempt, latest, next_retry)
        return latest

    registry, changes = update_registry(prior, observations, tracked_ids)
    times = [row["retrieved_at"] for row in observations]
    if feed_available:
        times.append(sources[DZSA]["retrieved_at"])
    collected_at = max(times, key=timestamp)
    if latest and timestamp(collected_at) <= timestamp(latest["collected_at"]):
        return latest
    report = {
        "collected_at": collected_at,
        "collected_at_local": timestamp(collected_at).astimezone(ZoneInfo(TIMEZONE)).isoformat(),
        "fresh_until": utc_stamp(timestamp(collected_at) + FRESH_FOR),
        "collection_run_id": run_id,
        "feed_attempt_at": last_attempt,
        "retry_at": next_retry,
        "tracked_ids": sorted(tracked_ids),
        "coverage_complete": False,  # Public indices cannot certify the whole server population.
        "provisional": provisional,
        "sources": sources,
        "changes": changes,
        **report_numbers(registry, originals, packs, feed_available),
    }
    report["growth"] = history_deltas(history, report)
    row = {key: report[key] for key in ("collected_at", "collection_run_id", "coverage_complete",
                                        "tracked_ids", "metrics", "changes", "sources")}
    row["observed_servers"] = [
        {
            "key": item["key"], "source": item["source"], "retrieved_at": item["retrieved_at"],
            "online": item["online"], "players": item["players"], "max_players": item["max_players"],
            "country": item.get("country"), "map": item.get("map"),
            "inventory_complete": item["inventory_complete"], "workshop_ids": [mod["id"] for mod in item["mods"]],
        }
        for item in report["servers"] if item["observed_this_collection"]
    ]
    (root / "reports").mkdir(exist_ok=True)
    with TemporaryDirectory(prefix=".server-collection-", dir=root) as temp:
        staged = Path(temp)
        outputs = {
            "latest.json": json_text(report),
            "registry.json": json_text(registry),
            "history.jsonl": (logged.rstrip("\n") + "\n" if logged else "") +
                             json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n",
        }
        for name, contents in outputs.items():
            (staged / name).write_text(contents, encoding="utf-8", newline="\n")
        reports = staged / "reports"
        render_reports(reports, report, [*history, row], sources, evidence["publisher_associations"], when,
                       originals, packs, combined_root=root / "reports")
        for name in outputs:
            (staged / name).replace(path / name)
        for output in reports.iterdir():
            output.replace(root / "reports" / output.name)
    if network and not feed_available:
        write_attempt(path, last_attempt, latest, next_retry)
    return report


def write_attempt(directory, last_attempt, latest, next_retry):
    # Attempt metadata throttles retries without altering the last verified snapshot.
    if last_attempt and (not latest or last_attempt != latest.get("feed_attempt_at")):
        scratch = directory / "attempt.tmp"
        scratch.write_text(json_text({"feed_attempt_at": last_attempt, "retry_at": next_retry}), encoding="utf-8", newline="\n")
        scratch.replace(directory / "attempt.json")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    result = collect(root, utc_now(), os.environ.get("GITHUB_RUN_ID"), network="--evidence-only" not in sys.argv,
                     fresh="--fresh" in sys.argv)
    if result:
        totals = result["metrics"]
        print(f"Verified inventory evidence covers {totals['either']} servers "
              f"({totals['direct']} direct, {totals['indirect']} indirect, {totals['both']} both).")
