"""Non-destructive repack candidate tracking, crawler-evidence import, and local asset fingerprinting."""
import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError

if __package__:
    from .collect_workshop import APP_ID, DETAILS_BATCH_SIZE, fetch_details, utc_stamp, valid_id
else:
    from collect_workshop import APP_ID, DETAILS_BATCH_SIZE, fetch_details, utc_stamp, valid_id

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
FINGERPRINT_EXTENSIONS = {".pbo", ".p3d", ".paa", ".rvmat", ".cpp", ".c", ".bin"}
CLASS_TOKEN = re.compile(r"\b(?:MTVM\w+|BRP_\w+)\b")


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


def refresh_steam_metadata(payload, now_utc, *, fetch_fn=fetch_details):
    """Refresh public Steam metadata for ID-bearing candidates without erasing status or failing on error."""
    candidates = payload.get("candidates", [])
    ids = sorted({row["id"] for row in candidates if row.get("id") and valid_id(row["id"])})
    checked_at = utc_stamp(now_utc)
    if not ids:
        payload["updated_at"] = checked_at
        payload["provider_status"] = {"status": "ok", "checked_ids": 0, "checked_at": checked_at}
        return payload

    details = {}
    errors = []
    for start in range(0, len(ids), DETAILS_BATCH_SIZE):
        batch = ids[start:start + DETAILS_BATCH_SIZE]
        try:
            details.update(fetch_fn(batch))
        except (OSError, ValueError, KeyError, URLError) as exc:
            errors.append(str(exc))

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
            row["steam_status"] = {
                "result": result_code,
                "title": detail.get("title"),
                "creator": str(detail.get("creator", "")) or None,
                "visibility": detail.get("visibility", 0),
                "banned": bool(detail.get("banned", False)),
                "subscribers": detail.get("subscriptions"),
            }
        else:
            row["steam_status"] = {"result": result_code, "available": False}

    payload["updated_at"] = checked_at
    payload["provider_status"] = {
        "status": "partial" if errors and details else ("unavailable" if errors else "ok"),
        "checked_ids": len(details),
        "requested_ids": len(ids),
        "checked_at": checked_at,
        "errors": errors,
    }
    return payload


def import_crawler_evidence(candidates_payload, evidence_payload):
    """Merge manual crawler evidence records into repack_candidates without touching repack_registry."""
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
            "matched_files": item.get("matched_files", []),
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
        else:
            existing["status"] = status
            merged_targets = set(existing.get("suspected_original_ids", [])) | set(item.get("target_original_ids", []))
            existing["suspected_original_ids"] = sorted(merged_targets)
            if overlap is not None:
                existing["overlap"] = overlap
            existing.setdefault("evidence", []).append(evidence_record)
        imported += 1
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


def update_candidates(root, now_utc, *, import_evidence=None, fingerprint_dirs=None, network=True):
    """Run candidate metadata refresh, optional evidence import, and optional incremental fingerprinting."""
    data = root / "data"
    candidates_path = data / "repack_candidates.json"
    payload = read_json(candidates_path)
    original_ids = {row["id"] for row in read_json(data / "latest.json")["items"]} if (data / "latest.json").exists() else set()
    pack_ids = {row["id"] for row in read_json(data / "repack_registry.json")["packs"]} if (data / "repack_registry.json").exists() else set()
    validate_candidates(payload, original_ids, pack_ids)

    if import_evidence:
        evidence = read_json(Path(import_evidence))
        payload, imported = import_crawler_evidence(payload, evidence)
        print(f"Imported {imported} crawler evidence record(s) into repack_candidates.json")

    if fingerprint_dirs:
        fp = fingerprint_local_assets(data / "asset_fingerprint_cache.json", fingerprint_dirs)
        print(f"Fingerprinted {fp['file_count']} local assets (hashed={fp['last_run']['hashed']}, reused={fp['last_run']['reused']})")

    if network:
        payload = refresh_steam_metadata(payload, now_utc)
    validate_candidates(payload, original_ids, pack_ids)
    write_json_atomic(candidates_path, payload)
    return payload


def main():
    parser = argparse.ArgumentParser(description="Update non-destructive repack candidates queue")
    parser.add_argument("--import-evidence", help="Path to manual WorkshopCrawler evidence JSON")
    parser.add_argument("--fingerprint-dir", action="append", default=[], help="Local asset directory to incrementally fingerprint")
    parser.add_argument("--no-network", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        result = update_candidates(
            root,
            datetime.now(timezone.utc),
            import_evidence=args.import_evidence,
            fingerprint_dirs=args.fingerprint_dir,
            network=not args.no_network,
        )
        print(json.dumps({
            "candidate_count": len(result.get("candidates", [])),
            "provider_status": result.get("provider_status"),
        }))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"::warning::Repack candidate update degraded safely: {exc}")


if __name__ == "__main__":
    main()
