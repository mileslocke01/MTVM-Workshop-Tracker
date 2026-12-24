"""Non-destructive repack candidate tracking, bounded Steam refresh, and local asset fingerprinting."""
import argparse
import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

if __package__:
    from .collect_workshop import APP_ID, DETAILS_BATCH_SIZE, DETAILS_URL, timestamp, utc_stamp, valid_id
else:
    from collect_workshop import APP_ID, DETAILS_BATCH_SIZE, DETAILS_URL, timestamp, utc_stamp, valid_id

ALLOWED_STATUSES = (
    "Unverified candidate",
    "Awaiting index coverage",
    "Shared asset match",
    "Probable partial repack",
    "Confirmed partial repack",
    "Confirmed original content",
    "Historical match",
    "Rejected false positive",
)
STATUS_RANK = {
    "Rejected false positive": -1,
    "Unverified candidate": 0,
    "Awaiting index coverage": 1,
    "Historical match": 2,
    "Shared asset match": 3,
    "Probable partial repack": 4,
    "Confirmed partial repack": 5,
    "Confirmed original content": 6,
}
STRONG_STATUSES = {
    "Shared asset match",
    "Probable partial repack",
    "Confirmed partial repack",
    "Confirmed original content",
}
M_PAK_CANDIDATE_IDS = {"3585422263", "3615825777", "3693133519", "3703009990"}
FINGERPRINT_EXTENSIONS = {".pbo", ".p3d", ".paa", ".rvmat", ".cpp", ".c", ".bin"}
CLASS_TOKEN = re.compile(r"\b(?:MTVM\w+|BRP_\w+)\b")

DEFAULT_REFRESH_BUDGET = 10
DEFAULT_METADATA_TTL = timedelta(hours=24)
DEFAULT_429_COOLDOWN = timedelta(minutes=30)
MIN_429_COOLDOWN = timedelta(seconds=60)
MAX_429_COOLDOWN = timedelta(hours=24)
DEFAULT_TIME_BUDGET_SECONDS = 8.0


class RateLimitedError(OSError):
    """Raised on HTTP 429 so candidate refresh halts immediately without sleeping."""

    def __init__(self, retry_after_seconds, reason="HTTP 429"):
        super().__init__(reason)
        self.retry_after_seconds = retry_after_seconds


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    scratch.replace(path)


def candidate_key(row):
    """Return a stable unique key for a candidate entry (Workshop ID or source_identifier)."""
    if row.get("id"):
        return f"id:{row['id']}"
    ident = row.get("source_identifier") or row.get("title")
    if not isinstance(ident, str) or not ident.strip():
        raise ValueError("Candidate entry requires either a valid Workshop ID or source_identifier")
    return f"src:{ident.strip()}"


def validate_candidates(payload, original_ids=None, confirmed_pack_ids=None):
    """Validate non-destructive candidate payload without mutating confirmed pack registries."""
    allowed = set(ALLOWED_STATUSES)
    seen = set()
    originals = set(original_ids or ())
    confirmed = set(confirmed_pack_ids or ())
    for row in payload.get("candidates", []):
        status = row.get("status")
        if status not in allowed:
            raise ValueError(f"Unsupported candidate status {status!r} for {row.get('title')}")
        item_id = row.get("id")
        if item_id is not None:
            if not valid_id(item_id):
                raise ValueError(f"Invalid candidate Workshop ID {item_id!r}")
            if item_id in originals:
                raise ValueError(f"Candidate ID {item_id} duplicates an original MTVM listing")
            if item_id in confirmed:
                raise ValueError(f"Candidate ID {item_id} is already in confirmed repack_registry.json")
        key = candidate_key(row)
        if key in seen:
            raise ValueError(f"Duplicate candidate entry {key}")
        seen.add(key)
    return payload


def parse_retry_after(header_value, now_utc):
    """Parse HTTP Retry-After into bounded seconds, using conservative fallback if absent/invalid."""
    if header_value is None:
        return int(DEFAULT_429_COOLDOWN.total_seconds())
    raw = str(header_value).strip()
    if raw.isdigit():
        seconds = int(raw)
        if seconds <= 0:
            return int(DEFAULT_429_COOLDOWN.total_seconds())
        return max(int(MIN_429_COOLDOWN.total_seconds()), min(seconds, int(MAX_429_COOLDOWN.total_seconds())))
    try:
        target = parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        delta = int((target.astimezone(timezone.utc) - now_utc).total_seconds())
        if delta <= 0:
            return int(DEFAULT_429_COOLDOWN.total_seconds())
        return max(int(MIN_429_COOLDOWN.total_seconds()), min(delta, int(MAX_429_COOLDOWN.total_seconds())))
    except (TypeError, ValueError, OverflowError):
        return int(DEFAULT_429_COOLDOWN.total_seconds())


def fetch_candidate_details(item_ids, *, now_utc=None, timeout=DEFAULT_TIME_BUDGET_SECONDS):
    """Fetch Steam GetPublishedFileDetails once within the remaining time budget (no retry sleeps)."""
    now_utc = now_utc or datetime.now(timezone.utc)
    ids = sorted(str(item_id) for item_id in item_ids)
    form = [("itemcount", str(len(ids)))]
    form.extend((f"publishedfileids[{index}]", item_id) for index, item_id in enumerate(ids))
    request = Request(
        DETAILS_URL,
        data=urlencode(form).encode("utf-8"),
        headers={
            "User-Agent": "MTVM-Workshop-Tracker/1.0",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    bounded_timeout = max(0.05, min(12.0, float(timeout)))
    try:
        with urlopen(request, timeout=bounded_timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        details = payload.get("response", {}).get("publishedfiledetails", [])
        by_id = {str(row.get("publishedfileid")): row for row in details if row.get("publishedfileid") is not None}
        if by_id.keys() != set(ids):
            raise ValueError("Steam returned missing or unexpected Workshop IDs")
        return by_id
    except HTTPError as error:
        if error.code == 429:
            retry_hdr = error.headers.get("Retry-After") if error.headers else None
            raise RateLimitedError(parse_retry_after(retry_hdr, now_utc), f"HTTP 429 (Retry-After={retry_hdr!r})") from error
        raise


def _evidence_signature(record):
    """Normalized immutable signature used for idempotent evidence deduplication."""
    return (
        record.get("kind"),
        record.get("source"),
        record.get("observed_at"),
        record.get("source_run_id"),
        record.get("snapshot_collected_at"),
        tuple(sorted(record.get("matched_files") or [])),
        tuple(sorted(record.get("matched_hashes") or [])),
        tuple(sorted(record.get("matched_tokens") or [])),
        tuple(sorted(record.get("current_server_keys") or [])),
        tuple(sorted(record.get("carried_forward_server_keys") or [])),
        record.get("note"),
    )


def score_candidate(row):
    """Compute deterministic evidence priority without popularity or correlated double-counting."""
    status = row.get("status", "Unverified candidate")
    if status == "Rejected false positive":
        return {"tier": "rejected", "score": -1000, "reasons": ["rejected_false_positive"]}

    score = 0
    reasons = []
    evidence = [ev for ev in (row.get("evidence") or []) if isinstance(ev, dict)]

    if any(ev.get("kind") == "explicit_credit" or ev.get("explicit_credit") is True for ev in evidence):
        score += 100
        reasons.append("explicit_mtvm_credit")

    unique_hashes = {h for ev in evidence for h in (ev.get("matched_hashes") or [])}
    unique_tokens = {t for ev in evidence for t in (ev.get("matched_tokens") or [])}
    unique_files = {f for ev in evidence for f in (ev.get("matched_files") or [])}
    if unique_hashes or unique_tokens or unique_files:
        score += 90
        reasons.append("verified_hash_or_classname")

    overlap = row.get("overlap") or {}
    matched_assets = int(overlap.get("matched_assets") or 0)
    total_assets = int(overlap.get("total_assets") or 0)
    pct = float(overlap.get("percent") or (matched_assets / total_assets * 100 if total_assets else 0.0))
    if matched_assets >= 3 or (matched_assets > 0 and pct >= 10.0):
        score += 80
        reasons.append("credible_content_overlap")
    elif matched_assets > 0:
        # Isolated single/low-ratio asset overlap is a verification lead, never strong repack proof.
        score += 15
        reasons.append("isolated_low_overlap")

    status_bonus = {
        "Confirmed partial repack": 50,
        "Confirmed original content": 50,
        "Probable partial repack": 40,
        "Shared asset match": 15,
        "Historical match": 20,
        "Awaiting index coverage": 10,
        "Unverified candidate": 0,
    }.get(status, 0)
    score += status_bonus
    if status_bonus:
        reasons.append(f"status:{status}")

    # Prioritize the four existing M_Pak candidates for verification without overriding stronger evidence.
    if row.get("id") in M_PAK_CANDIDATE_IDS or str(row.get("source_identifier", "")).startswith("M_Pak1"):
        score += 25
        reasons.append("mpak_verification_priority")

    # Deduplicate server keys across co-occurrence records so repeated snapshots never inflate score.
    unique_curr = {k for ev in evidence if ev.get("kind") == "server_cooccurrence" for k in (ev.get("current_server_keys") or [])}
    unique_hist = {k for ev in evidence if ev.get("kind") == "server_cooccurrence" for k in (ev.get("carried_forward_server_keys") or [])} - unique_curr
    co_bonus = min(len(unique_curr) * 2 + len(unique_hist), 15)
    if co_bonus:
        score += co_bonus
        reasons.append("weak_server_cooccurrence")

    if score >= 80:
        tier = "strong_evidence"
    elif "mpak_verification_priority" in reasons or status == "Awaiting index coverage":
        tier = "priority_verification"
    elif "isolated_low_overlap" in reasons or status == "Shared asset match":
        tier = "shared_asset_lead"
    else:
        tier = "weak_lead"
    return {"tier": tier, "score": score, "reasons": reasons}


def prioritize_candidates(candidates):
    """Attach deterministic priority metadata and return candidates ordered by evidence strength."""
    for row in candidates:
        row["priority"] = score_candidate(row)
    return sorted(candidates, key=lambda row: (-row["priority"]["score"], candidate_key(row)))


def ingest_server_leads(payload, servers_latest, original_ids=None, confirmed_pack_ids=None):
    """Idempotently ingest eligible leads from read-only servers/latest.json into repack_candidates."""
    if not servers_latest:
        return payload, {"status": "no_server_snapshot", "added": 0, "updated": 0, "skipped_identical": 0, "excluded": 0}

    originals = set(original_ids or ())
    confirmed = set(confirmed_pack_ids or ())
    snapshot_at = servers_latest.get("collected_at")
    run_id = servers_latest.get("collection_run_id")

    intake_state = payload.setdefault("intake_state", {})
    last_snap = intake_state.get("last_server_snapshot") or {}
    if snapshot_at and last_snap.get("collected_at") == snapshot_at and last_snap.get("collection_run_id") == run_id:
        prioritize_candidates(payload.get("candidates", []))
        return payload, {
            "status": "already_ingested",
            "collected_at": snapshot_at,
            "collection_run_id": run_id,
            "added": 0,
            "updated": 0,
            "skipped_identical": len(servers_latest.get("repack_candidates", [])),
            "excluded": 0,
        }

    server_by_key = {srv["key"]: srv for srv in servers_latest.get("servers", []) if srv.get("key")}
    by_key = {candidate_key(row): row for row in payload.get("candidates", [])}

    added, updated, skipped_identical, excluded = 0, 0, 0, 0
    for lead in servers_latest.get("repack_candidates", []):
        item_id = str(lead.get("id") or "").strip()
        if not valid_id(item_id):
            excluded += 1
            continue
        if item_id in originals or item_id in confirmed:
            excluded += 1
            continue

        server_keys = sorted({str(k) for k in lead.get("server_keys", []) if k})
        current_keys, carried_keys, current_times, all_times = [], [], [], []
        for sk in server_keys:
            srv = server_by_key.get(sk)
            obs = srv.get("latest_observed_at") if srv else None
            if obs:
                all_times.append(obs)
            if srv and srv.get("observed_this_collection") is True:
                current_keys.append(sk)
                if obs:
                    current_times.append(obs)
            else:
                carried_keys.append(sk)

        observed_at = (
            max(current_times, key=timestamp) if current_times
            else (max(all_times, key=timestamp) if all_times else snapshot_at)
        )
        ev_record = {
            "kind": "server_cooccurrence",
            "source": "data/servers/latest.json",
            "observed_at": observed_at,
            "snapshot_collected_at": snapshot_at,
            "source_run_id": run_id,
            "current_server_keys": current_keys,
            "carried_forward_server_keys": carried_keys,
            "server_count": len(server_keys),
            "basis": lead.get("basis"),
        }

        key = f"id:{item_id}"
        existing = by_key.get(key)
        if existing is None:
            record = {
                "id": item_id,
                "title": (lead.get("title") or "").strip() or f"Workshop {item_id}",
                "source_identifier": (lead.get("title") or "").strip() or item_id,
                "status": "Unverified candidate",
                "suspected_original_ids": [],
                "overlap": None,
                "first_observed_at": observed_at,
                "last_seen_at": observed_at,
                "evidence": [ev_record],
                "last_checked_at": None,
                "steam_status": None,
            }
            payload.setdefault("candidates", []).append(record)
            by_key[key] = record
            added += 1
            continue

        if existing.get("status") == "Rejected false positive":
            excluded += 1
            continue

        # Preserve status, existing metadata, and first_observed_at strictly.
        if existing.get("first_observed_at") is None and observed_at:
            existing["first_observed_at"] = observed_at

        existing_ev = existing.setdefault("evidence", [])
        existing_sigs = {_evidence_signature(ev) for ev in existing_ev if isinstance(ev, dict)}
        sig = _evidence_signature(ev_record)
        if sig in existing_sigs:
            skipped_identical += 1
            continue

        existing_ev.append(ev_record)
        # Only current observations advance last_seen_at; historical carried-forward records do not.
        if current_keys and observed_at:
            prior_last = existing.get("last_seen_at")
            if not prior_last or timestamp(observed_at) > timestamp(prior_last):
                existing["last_seen_at"] = observed_at
        updated += 1

    intake_state["last_server_snapshot"] = {
        "collected_at": snapshot_at,
        "collection_run_id": run_id,
        "ingested_at": snapshot_at,
    }
    prioritize_candidates(payload.get("candidates", []))
    return payload, {
        "status": "ingested",
        "collected_at": snapshot_at,
        "collection_run_id": run_id,
        "added": added,
        "updated": updated,
        "skipped_identical": skipped_identical,
        "excluded": excluded,
    }


def _select_refresh_candidates(candidates, now_utc, *, budget, ttl, cursor_id):
    """Select up to `budget` due candidates using TTL filter, evidence priority, and rotating cursor."""
    due = []
    skipped_ttl = 0
    for row in candidates:
        item_id = row.get("id")
        if not item_id or not valid_id(item_id) or row.get("status") == "Rejected false positive":
            continue
        last_checked = row.get("last_checked_at")
        if last_checked and row.get("steam_status") is not None:
            if now_utc - timestamp(last_checked) < ttl:
                skipped_ttl += 1
                continue
        due.append(row)

    # Sort never-checked and higher-priority tiers first; rotate IDs past cursor_id fairly within each tier.
    tier_rank = {"strong_evidence": 0, "priority_verification": 1, "shared_asset_lead": 2, "weak_lead": 3}

    def sort_key(row):
        never_checked = 0 if row.get("last_checked_at") is None else 1
        tier = tier_rank.get(score_candidate(row)["tier"], 3)
        after_cursor = 0 if (not cursor_id or str(row["id"]) > str(cursor_id)) else 1
        return (never_checked, tier, after_cursor, str(row["id"]))

    ordered = sorted(due, key=sort_key)
    selected = ordered[:max(0, budget)]
    return selected, skipped_ttl, len(due)


def refresh_steam_metadata(
    payload,
    now_utc,
    *,
    fetch_fn=None,
    budget=DEFAULT_REFRESH_BUDGET,
    ttl=DEFAULT_METADATA_TTL,
    time_budget_seconds=DEFAULT_TIME_BUDGET_SECONDS,
):
    """Bounded Steam metadata refresh with hard HTTP deadline, TTL cache, cursor, and 429 cooldown."""
    candidates = payload.get("candidates", [])
    checked_at = utc_stamp(now_utc)
    refresh_state = payload.setdefault("refresh_state", {})
    retry_until = refresh_state.get("retry_after_until")

    if retry_until and now_utc < timestamp(retry_until):
        payload["updated_at"] = checked_at
        payload["provider_status"] = {
            "status": "rate_limited_cooldown",
            "checked_ids": 0,
            "requested_ids": 0,
            "checked_at": checked_at,
            "retry_after_until": retry_until,
            "errors": [],
        }
        return payload

    selected, skipped_ttl, total_due = _select_refresh_candidates(
        candidates, now_utc, budget=budget, ttl=ttl, cursor_id=refresh_state.get("cursor_id")
    )
    ids = [row["id"] for row in selected]
    if not ids:
        payload["updated_at"] = checked_at
        payload["provider_status"] = {
            "status": "ok",
            "checked_ids": 0,
            "requested_ids": 0,
            "skipped_ttl": skipped_ttl,
            "total_due": total_due,
            "checked_at": checked_at,
            "errors": [],
        }
        return payload

    deadline_mono = time.monotonic() + float(time_budget_seconds)
    details = {}
    errors = []
    rate_limited_until = None
    last_processed_id = refresh_state.get("cursor_id")

    for start in range(0, len(ids), DETAILS_BATCH_SIZE):
        remaining = deadline_mono - time.monotonic()
        if remaining <= 0:
            errors.append("Time budget reached")
            break
        batch = ids[start:start + DETAILS_BATCH_SIZE]
        try:
            if fetch_fn is not None:
                batch_details = fetch_fn(batch)
            else:
                batch_details = fetch_candidate_details(batch, now_utc=now_utc, timeout=remaining)
            details.update(batch_details)
            last_processed_id = batch[-1]
        except RateLimitedError as exc:
            rate_limited_until = utc_stamp(now_utc + timedelta(seconds=exc.retry_after_seconds))
            refresh_state["retry_after_until"] = rate_limited_until
            errors.append(str(exc))
            break
        except HTTPError as exc:
            if exc.code == 429:
                retry_hdr = exc.headers.get("Retry-After") if exc.headers else None
                secs = parse_retry_after(retry_hdr, now_utc)
                rate_limited_until = utc_stamp(now_utc + timedelta(seconds=secs))
                refresh_state["retry_after_until"] = rate_limited_until
                errors.append(f"HTTP 429 (Retry-After={retry_hdr!r})")
                break
            errors.append(f"HTTP {exc.code}")
            break
        except (OSError, ValueError, KeyError, URLError) as exc:
            errors.append(str(exc))
            break

    unchanged_count = 0
    for row in candidates:
        item_id = row.get("id")
        if not item_id or item_id not in details:
            continue
        detail = details[item_id]
        result_code = detail.get("result")
        row["last_checked_at"] = checked_at
        if result_code == 1 and str(detail.get("consumer_app_id")) == str(APP_ID):
            title = detail.get("title")
            if isinstance(title, str) and title.strip() and not row.get("title"):
                row["title"] = title.strip()
            new_steam = {
                "result": result_code,
                "title": detail.get("title"),
                "creator": str(detail.get("creator", "")) or None,
                "visibility": detail.get("visibility", 0),
                "banned": bool(detail.get("banned", False)),
                "subscribers": detail.get("subscriptions"),
            }
            if row.get("steam_status") == new_steam:
                unchanged_count += 1
            else:
                row["steam_status"] = new_steam
        else:
            row["steam_status"] = {"result": result_code, "available": False}

    if details and not rate_limited_until:
        refresh_state.pop("retry_after_until", None)
    if last_processed_id:
        refresh_state["cursor_id"] = last_processed_id
    refresh_state["budget"] = budget

    if rate_limited_until:
        status_flag = "rate_limited"
    elif errors and details:
        status_flag = "partial"
    elif errors:
        status_flag = "unavailable"
    else:
        status_flag = "ok"

    payload["updated_at"] = checked_at
    payload["provider_status"] = {
        "status": status_flag,
        "checked_ids": len(details),
        "requested_ids": len(ids),
        "skipped_ttl": skipped_ttl,
        "total_due": total_due,
        "unchanged_cached": unchanged_count,
        "retry_after_until": rate_limited_until,
        "checked_at": checked_at,
        "errors": errors,
    }
    return payload


def import_crawler_evidence(candidates_payload, evidence_payload):
    """Merge deduplicated crawler evidence without promoting or silently downgrading reviewed decisions."""
    by_key = {candidate_key(row): row for row in candidates_payload.get("candidates", [])}
    imported = 0
    for item in evidence_payload.get("matches", []):
        key = candidate_key(item)
        status = item.get("status", "Unverified candidate")
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"Unsupported evidence status {status!r}")
        existing = by_key.get(key)
        overlap = None
        if item.get("matched_assets") is not None and item.get("total_assets"):
            matched = int(item["matched_assets"])
            total = int(item["total_assets"])
            overlap = {
                "matched_assets": matched,
                "total_assets": total,
                "percent": round(matched / total * 100, 1),
                "target_original_ids": sorted(set(item.get("target_original_ids", []))),
                "note": item.get("note"),
            }
        evidence_record = {
            "kind": "crawler_evidence",
            "source": item.get("evidence_source") or "WorkshopCrawler",
            "observed_at": item.get("observed_at"),
            "matched_files": sorted(set(item.get("matched_files", []))),
            "matched_hashes": sorted(set(item.get("matched_hashes", []))),
            "matched_tokens": sorted(set(item.get("matched_tokens", []))),
            "note": item.get("note"),
        }
        if existing is None:
            existing = {
                "id": item.get("id"),
                "title": item.get("title") or item.get("source_identifier") or item.get("id"),
                "source_identifier": item.get("source_identifier") or item.get("title"),
                "status": status,
                "suspected_original_ids": sorted(set(item.get("target_original_ids", []))),
                "overlap": overlap,
                "evidence": [evidence_record],
                "last_checked_at": None,
                "steam_status": None,
            }
            candidates_payload.setdefault("candidates", []).append(existing)
            by_key[key] = existing
            imported += 1
            continue

        # Never reopen Rejected false positive or silently downgrade an established review status.
        current_status = existing.get("status", "Unverified candidate")
        if current_status != "Rejected false positive":
            if STATUS_RANK.get(status, 0) > STATUS_RANK.get(current_status, 0):
                existing["status"] = status
        merged_targets = set(existing.get("suspected_original_ids", [])) | set(item.get("target_original_ids", []))
        existing["suspected_original_ids"] = sorted(merged_targets)
        if overlap is not None:
            existing["overlap"] = overlap

        existing_ev = existing.setdefault("evidence", [])
        existing_sigs = {_evidence_signature(ev) for ev in existing_ev if isinstance(ev, dict)}
        if _evidence_signature(evidence_record) not in existing_sigs:
            existing_ev.append(evidence_record)
            imported += 1

    prioritize_candidates(candidates_payload.get("candidates", []))
    candidates_payload["updated_at"] = utc_stamp(datetime.now(timezone.utc))
    return candidates_payload, imported


def fingerprint_local_assets(cache_path, scan_roots):
    """Incrementally SHA-256 fingerprint local asset files, skipping unchanged size/mtime entries."""
    cache = read_json(cache_path) if cache_path.exists() else {"files": {}, "updated_at": None}
    prior = cache.get("files", {})
    next_files = {}
    hashed, reused = 0, 0
    for root_dir in [Path(p) for p in scan_roots]:
        if not root_dir.exists():
            continue
        for path in sorted(root_dir.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in FINGERPRINT_EXTENSIONS:
                continue
            stat = path.stat()
            rel_key = path.as_posix()
            cached = prior.get(rel_key)
            if cached and cached.get("size") == stat.st_size and cached.get("mtime_ns") == stat.st_mtime_ns:
                next_files[rel_key] = cached
                reused += 1
                continue
            digest = hashlib.sha256()
            tokens = set()
            with path.open("rb") as handle:
                while chunk := handle.read(65536):
                    digest.update(chunk)
                    if path.suffix.lower() in {".cpp", ".c", ".rvmat"}:
                        text = chunk.decode("utf-8", errors="ignore")
                        tokens.update(CLASS_TOKEN.findall(text))
            next_files[rel_key] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": digest.hexdigest(),
                "tokens": sorted(tokens)[:25],
            }
            hashed += 1
    updated = {
        "schema_version": 1,
        "updated_at": utc_stamp(datetime.now(timezone.utc)),
        "file_count": len(next_files),
        "last_run": {"hashed": hashed, "reused": reused},
        "files": next_files,
    }
    write_json_atomic(cache_path, updated)
    return updated


def update_candidates(
    root,
    now_utc,
    *,
    import_evidence=None,
    fingerprint_dirs=None,
    network=True,
    ingest_servers=True,
    budget=DEFAULT_REFRESH_BUDGET,
    dry_run=False,
):
    """Run candidate intake from servers/latest.json, optional evidence import, fingerprinting, and bounded refresh."""
    data = root / "data"
    candidates_path = data / "repack_candidates.json"
    payload = read_json(candidates_path)
    original_ids = {row["id"] for row in read_json(data / "latest.json")["items"]} if (data / "latest.json").exists() else set()
    pack_ids = {row["id"] for row in read_json(data / "repack_registry.json")["packs"]} if (data / "repack_registry.json").exists() else set()
    validate_candidates(payload, original_ids, pack_ids)

    intake_summary = None
    if ingest_servers:
        servers_path = data / "servers" / "latest.json"
        servers_latest = read_json(servers_path) if servers_path.exists() else None
        payload, intake_summary = ingest_server_leads(payload, servers_latest, original_ids, pack_ids)

    if import_evidence:
        evidence = read_json(Path(import_evidence))
        payload, imported = import_crawler_evidence(payload, evidence)
        print(f"Imported {imported} crawler evidence record(s) into repack_candidates.json")

    if fingerprint_dirs:
        fp = fingerprint_local_assets(data / "asset_fingerprint_cache.json", fingerprint_dirs)
        print(f"Fingerprinted {fp['file_count']} local assets (hashed={fp['last_run']['hashed']}, reused={fp['last_run']['reused']})")

    if network:
        payload = refresh_steam_metadata(payload, now_utc, budget=budget)
    else:
        prioritize_candidates(payload.get("candidates", []))

    if intake_summary is not None:
        payload.setdefault("intake_state", {})["last_summary"] = intake_summary

    validate_candidates(payload, original_ids, pack_ids)
    if not dry_run:
        write_json_atomic(candidates_path, payload)
    return payload


def main():
    parser = argparse.ArgumentParser(description="Update non-destructive repack candidates queue")
    parser.add_argument("--import-evidence", help="Path to manual WorkshopCrawler evidence JSON")
    parser.add_argument("--fingerprint-dir", action="append", default=[], help="Local asset directory to incrementally fingerprint")
    parser.add_argument("--budget", type=int, default=int(os.environ.get("CANDIDATE_REFRESH_BUDGET", DEFAULT_REFRESH_BUDGET)))
    parser.add_argument("--no-network", action="store_true")
    parser.add_argument("--no-server-intake", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        result = update_candidates(
            root,
            datetime.now(timezone.utc),
            import_evidence=args.import_evidence,
            fingerprint_dirs=args.fingerprint_dir,
            network=not args.no_network,
            ingest_servers=not args.no_server_intake,
            budget=args.budget,
            dry_run=args.dry_run,
        )
        print(json.dumps({
            "candidate_count": len(result.get("candidates", [])),
            "intake_summary": (result.get("intake_state") or {}).get("last_summary"),
            "provider_status": result.get("provider_status"),
        }))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"::warning::Repack candidate update degraded safely: {exc}")


if __name__ == "__main__":
    main()
