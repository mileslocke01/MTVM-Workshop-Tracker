import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import collect_candidates as candidates
from scripts import collect_collections as collections
from scripts import report_workshop as reporter
from scripts import workshop_report_data as report_data

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _offline_servers_snapshot(collected_at, run_id, *, leads, servers):
    return {
        "collected_at": collected_at,
        "collection_run_id": run_id,
        "repack_candidates": leads,
        "servers": servers,
    }


class CandidateAndCollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(ROOT / "data", self.root / "data")
        shutil.copytree(ROOT / "reports", self.root / "reports")

    def test_seeded_candidates_preserve_all_7_and_reject_confirmed_overlap(self):
        payload = candidates.read_json(self.root / "data" / "repack_candidates.json")
        pack_ids = {row["id"] for row in candidates.read_json(self.root / "data" / "repack_registry.json")["packs"]}
        original_ids = {row["id"] for row in candidates.read_json(self.root / "data" / "latest.json")["items"]}
        candidates.validate_candidates(payload, original_ids, pack_ids)
        ids_and_names = {row.get("id") or row.get("source_identifier") for row in payload["candidates"]}
        for expected in ("3843169967", "3843751597", "3585422263", "3615825777", "3693133519", "3703009990", "AwakeningProcedure"):
            self.assertIn(expected, ids_and_names)
        self.assertFalse(pack_ids & {row["id"] for row in payload["candidates"] if row.get("id")})

        # Importing evidence updates unverified candidate safely without touching repack_registry.json
        evidence = {
            "matches": [
                {
                    "id": "3843169967",
                    "status": "Probable partial repack",
                    "matched_assets": 4,
                    "total_assets": 20,
                    "target_original_ids": ["3842450523"],
                    "matched_files": ["mtvm408.p3d"],
                    "note": "Crawler match preview",
                }
            ]
        }
        updated, count = candidates.import_crawler_evidence(payload, evidence)
        self.assertEqual(count, 1)
        row = next(item for item in updated["candidates"] if item.get("id") == "3843169967")
        self.assertEqual(row["status"], "Probable partial repack")
        self.assertEqual(row["overlap"]["percent"], 20.0)

        # Duplicate evidence import is deduplicated and cannot silently downgrade or reopen rejected entries
        updated2, count2 = candidates.import_crawler_evidence(updated, evidence)
        self.assertEqual(count2, 0)
        downgrade, _ = candidates.import_crawler_evidence(updated2, {"matches": [{"id": "3843169967", "status": "Unverified candidate"}]})
        self.assertEqual(next(item for item in downgrade["candidates"] if item.get("id") == "3843169967")["status"], "Probable partial repack")

    def test_server_intake_exclusions_idempotency_and_historical_vs_current(self):
        # Use a fixed temporary queue, not the growing published candidate registry.
        # A live run may already have ingested the IDs below and recorded different timestamps.
        cand_path = self.root / "data" / "repack_candidates.json"
        cand_payload = {"schema_version": 1, "candidates": []}
        cand_payload["candidates"].append({
            "id": "9999000001",
            "title": "Vanilla Scope Pack",
            "source_identifier": "Vanilla Scope Pack",
            "status": "Rejected false positive",
            "suspected_original_ids": [],
            "overlap": None,
            "first_observed_at": "2026-12-01T00:00:00Z",
            "evidence": [{"kind": "manual_review", "note": "Verified unrelated"}],
            "last_checked_at": None,
            "steam_status": None,
        })
        _write_json(cand_path, cand_payload)

        original_id = "3818579618"  # BRP (original)
        confirmed_pack_id = "3760914787"  # M_Pak_Weapons (confirmed)
        new_lead_id = "2443122116"  # SNAFU Weapons
        hist_lead_id = "2143128974"  # Advanced Weapon Scopes (historical carried-forward only)
        # Fix the exclusions as well; these files are only in the temporary test root.
        _write_json(self.root / "data" / "latest.json", {"items": [{"id": original_id}]})
        _write_json(self.root / "data" / "repack_registry.json", {"packs": [{"id": confirmed_pack_id}]})

        servers_snap = _offline_servers_snapshot(
            "2026-12-24T10:17:00Z",
            "run-101",
            leads=[
                {"id": original_id, "title": "BRP", "server_keys": ["1.1.1.1:2302"], "basis": "co-occurs"},
                {"id": confirmed_pack_id, "title": "M_Pak_Weapons", "server_keys": ["1.1.1.1:2302"], "basis": "co-occurs"},
                {"id": "9999000001", "title": "Vanilla Scope Pack", "server_keys": ["1.1.1.1:2302"], "basis": "co-occurs"},
                {"id": new_lead_id, "title": "SNAFU Weapons", "server_keys": ["1.1.1.1:2302", "2.2.2.2:2302"], "basis": "co-occurs"},
                {"id": hist_lead_id, "title": "Advanced Weapon Scopes", "server_keys": ["2.2.2.2:2302"], "basis": "co-occurs"},
            ],
            servers=[
                {"key": "1.1.1.1:2302", "observed_this_collection": True, "latest_observed_at": "2026-12-24T10:16:30Z"},
                {"key": "2.2.2.2:2302", "observed_this_collection": False, "latest_observed_at": "2026-12-20T05:00:00Z"},
            ],
        )
        _write_json(self.root / "data" / "servers" / "latest.json", servers_snap)
        servers_bytes_before = (self.root / "data" / "servers" / "latest.json").read_bytes()
        registry_before = (self.root / "data" / "repack_registry.json").read_bytes()
        latest_before = (self.root / "data" / "latest.json").read_bytes()

        res1 = candidates.update_candidates(self.root, NOW, network=False)
        by_id = {row["id"]: row for row in res1["candidates"] if row.get("id")}
        self.assertNotIn(original_id, by_id)
        self.assertNotIn(confirmed_pack_id, by_id)
        self.assertEqual(by_id["9999000001"]["status"], "Rejected false positive")
        self.assertEqual(len(by_id["9999000001"]["evidence"]), 1)

        snafu = by_id[new_lead_id]
        self.assertEqual(snafu["first_observed_at"], "2026-12-24T10:16:30Z")
        self.assertEqual(snafu["last_seen_at"], "2026-12-24T10:16:30Z")
        self.assertEqual(snafu["evidence"][0]["current_server_keys"], ["1.1.1.1:2302"])
        self.assertEqual(snafu["evidence"][0]["carried_forward_server_keys"], ["2.2.2.2:2302"])

        # Reprocessing the exact same server snapshot is strictly idempotent
        res2 = candidates.update_candidates(self.root, NOW + timedelta(minutes=5), network=False)
        snafu2 = next(row for row in res2["candidates"] if row.get("id") == new_lead_id)
        self.assertEqual(len(snafu2["evidence"]), 1)
        self.assertEqual(snafu2["last_seen_at"], "2026-12-24T10:16:30Z")
        self.assertEqual(res2["intake_state"]["last_summary"]["status"], "already_ingested")

        # Historical-only newer run must NOT advance last_seen_at for hist_lead_id
        servers_snap2 = _offline_servers_snapshot(
            "2026-12-24T13:17:00Z",
            "run-102",
            leads=[{"id": hist_lead_id, "title": "Advanced Weapon Scopes", "server_keys": ["2.2.2.2:2302"], "basis": "co-occurs"}],
            servers=[{"key": "2.2.2.2:2302", "observed_this_collection": False, "latest_observed_at": "2026-12-20T05:00:00Z"}],
        )
        _write_json(self.root / "data" / "servers" / "latest.json", servers_snap2)
        servers2_bytes_before = (self.root / "data" / "servers" / "latest.json").read_bytes()
        res3 = candidates.update_candidates(self.root, NOW + timedelta(hours=3), network=False)
        hist_row = next(row for row in res3["candidates"] if row.get("id") == hist_lead_id)
        self.assertEqual(hist_row["last_seen_at"], "2026-12-20T05:00:00Z")

        # Guardrails: read-only servers/latest.json, repack_registry.json, and latest.json untouched
        self.assertEqual((self.root / "data" / "repack_registry.json").read_bytes(), registry_before)
        self.assertEqual((self.root / "data" / "latest.json").read_bytes(), latest_before)
        self.assertEqual((self.root / "data" / "servers" / "latest.json").read_bytes(), servers2_bytes_before)

    def test_missing_servers_latest_is_safe_noop(self):
        (self.root / "data" / "servers" / "latest.json").unlink(missing_ok=True)
        res = candidates.update_candidates(self.root, NOW, network=False)
        self.assertEqual(res["intake_state"]["last_summary"]["status"], "no_server_snapshot")

    def test_evidence_prioritization_prevents_weak_leads_from_outranking_strong_evidence_or_mpak(self):
        # Fixed evidence fixtures prevent new live candidates or changed review states
        # from silently replacing the rows exercised by this unit test.
        payload = {"schema_version": 1, "candidates": [
            {
                "id": "3585422263",
                "title": "M_Pak1",
                "source_identifier": "M_Pak1",
                "status": "Awaiting index coverage",
                "evidence": [],
            },
            {
                "id": None,
                "title": "Top Shelf Development",
                "source_identifier": "AwakeningProcedure",
                "status": "Shared asset match",
                "overlap": {"matched_assets": 1, "total_assets": 64, "percent": 1.6},
                "evidence": [],
            },
        ]}
        # Add popular SNAFU Weapons weak co-install lead with 12 servers (even duplicated across 2 records) & 500k subscribers
        payload["candidates"].append({
            "id": "2443122116",
            "title": "SNAFU Weapons",
            "source_identifier": "SNAFU Weapons",
            "status": "Unverified candidate",
            "suspected_original_ids": [],
            "overlap": None,
            "evidence": [
                {
                    "kind": "server_cooccurrence",
                    "current_server_keys": [f"10.0.0.{i}:2302" for i in range(1, 13)],
                    "carried_forward_server_keys": [],
                },
                {
                    "kind": "server_cooccurrence",
                    "current_server_keys": [f"10.0.0.{i}:2302" for i in range(1, 13)],
                    "carried_forward_server_keys": [],
                },
            ],
            "last_checked_at": None,
            "steam_status": {"result": 1, "title": "SNAFU Weapons", "subscribers": 500000},
        })
        # Add independently corroborated repack with verified distinctive hash/classname
        payload["candidates"].append({
            "id": "3999888777",
            "title": "Corroborated Pack",
            "source_identifier": "Corroborated Pack",
            "status": "Probable partial repack",
            "suspected_original_ids": ["3842230025"],
            "overlap": {"matched_assets": 12, "total_assets": 40, "percent": 30.0},
            "evidence": [{"kind": "crawler_evidence", "matched_hashes": ["deadbeef"], "matched_tokens": ["MTVM50_Rifle"]}],
            "last_checked_at": None,
            "steam_status": None,
        })
        ordered = candidates.prioritize_candidates(payload["candidates"])
        by_ident = {row.get("id") or row.get("source_identifier"): row for row in ordered}
        self.assertEqual(len(ordered), 4)
        self.assertEqual(len(by_ident), len(ordered))
        # Corroborated strong_evidence > M_Pak1 (priority_verification) > Top Shelf 1/64 (shared_asset_lead) > SNAFU (weak_lead)
        self.assertEqual(by_ident["3999888777"]["priority"]["tier"], "strong_evidence")
        self.assertEqual(by_ident["3585422263"]["priority"]["tier"], "priority_verification")
        self.assertEqual(by_ident["AwakeningProcedure"]["priority"]["tier"], "shared_asset_lead")
        self.assertEqual(by_ident["AwakeningProcedure"]["priority"]["score"], 30)
        self.assertEqual(by_ident["AwakeningProcedure"]["status"], "Shared asset match")
        self.assertEqual(by_ident["2443122116"]["priority"]["tier"], "weak_lead")
        self.assertGreater(by_ident["3999888777"]["priority"]["score"], by_ident["3585422263"]["priority"]["score"])
        self.assertGreater(by_ident["3585422263"]["priority"]["score"], by_ident["AwakeningProcedure"]["priority"]["score"])
        self.assertGreater(by_ident["AwakeningProcedure"]["priority"]["score"], by_ident["2443122116"]["priority"]["score"])

    def test_hard_http_time_budget_and_timeout_enforcement(self):
        # Verify urlopen timeout is bounded by remaining budget and zero retry sleeps occur on timeout/429/503
        cand_rows = [
            {
                "id": f"391000000{idx}",
                "title": f"Timed {idx}",
                "source_identifier": f"Timed {idx}",
                "status": "Unverified candidate",
                "suspected_original_ids": [],
                "overlap": None,
                "evidence": [],
                "last_checked_at": None,
                "steam_status": {"result": 1, "title": f"Timed {idx}", "subscribers": 77},
            }
            for idx in range(1, 5)
        ]
        payload = {"schema_version": 1, "candidates": cand_rows}
        seen_timeouts = []

        def fake_urlopen(request, timeout=None):
            seen_timeouts.append(timeout)
            raise TimeoutError("timed out")

        with (
            patch.object(candidates, "urlopen", side_effect=fake_urlopen),
            patch.object(candidates.time, "sleep") as sleep_mock,
            patch.object(candidates, "DETAILS_BATCH_SIZE", 2),
        ):
            res = candidates.refresh_steam_metadata(payload, NOW, budget=4, time_budget_seconds=1.5)
        sleep_mock.assert_not_called()
        self.assertEqual(len(seen_timeouts), 1)
        self.assertLessEqual(seen_timeouts[0], 1.5)
        self.assertEqual(res["provider_status"]["status"], "unavailable")
        self.assertTrue(all(row["steam_status"]["subscribers"] == 77 for row in res["candidates"]))

        # Verify batch 2 stops immediately if remaining monotonic budget is exhausted after batch 1
        clock = iter([100.0, 100.2, 109.0])  # start, before batch 1 (remaining=7.8s), before batch 2 (remaining=-1.0s)

        class OkResp:
            def __init__(self, ids):
                self._body = json.dumps({"response": {"publishedfiledetails": [
                    {"publishedfileid": i, "result": 1, "consumer_app_id": 221100, "title": f"T {i}", "subscriptions": 10}
                    for i in ids
                ]}}).encode("utf-8")

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        batch_calls = []

        def ok_urlopen(request, timeout=None):
            batch_calls.append(timeout)
            return OkResp(["3910000001", "3910000002"])

        with (
            patch.object(candidates, "urlopen", side_effect=ok_urlopen),
            patch.object(candidates.time, "monotonic", side_effect=lambda: next(clock)),
            patch.object(candidates.time, "sleep") as sleep_mock,
            patch.object(candidates, "DETAILS_BATCH_SIZE", 2),
        ):
            res2 = candidates.refresh_steam_metadata({"schema_version": 1, "candidates": cand_rows}, NOW, budget=4, time_budget_seconds=8.0)
        sleep_mock.assert_not_called()
        self.assertEqual(len(batch_calls), 1)
        self.assertLessEqual(batch_calls[0], 8.0)
        self.assertEqual(res2["refresh_state"]["cursor_id"], "3910000002")
        self.assertIn("Time budget reached", res2["provider_status"]["errors"])

    def test_bounded_metadata_refresh_cursor_ttl_429_and_error_preservation(self):
        # Build 6 due candidates (all expired or never checked) + verify budget=2 rotates & skips TTL
        cand_rows = []
        for idx in range(1, 7):
            cand_rows.append({
                "id": f"390000000{idx}",
                "title": f"Lead {idx}",
                "source_identifier": f"Lead {idx}",
                "status": "Unverified candidate",
                "suspected_original_ids": [],
                "overlap": None,
                "evidence": [],
                "last_checked_at": None,
                "steam_status": {"result": 1, "title": f"Lead {idx}", "creator": "76561198000000001", "visibility": 0, "banned": False, "subscribers": 42},
            })
        payload = {"schema_version": 1, "candidates": cand_rows}

        def fake_fetch(batch):
            return {
                item_id: {
                    "result": 1, "consumer_app_id": 221100, "creator": "76561198000000001",
                    "title": f"Lead {item_id[-1]}", "visibility": 0, "banned": False, "subscriptions": 42,
                }
                for item_id in batch
            }

        # Run 1: budget=2 checks first 2 and caches unchanged
        p1 = candidates.refresh_steam_metadata(payload, NOW, fetch_fn=fake_fetch, budget=2)
        self.assertEqual(p1["provider_status"]["checked_ids"], 2)
        self.assertEqual(p1["provider_status"]["unchanged_cached"], 2)
        self.assertEqual(p1["refresh_state"]["cursor_id"], "3900000002")

        # Run 2 (1 hour later, within 24h TTL): skips the 2 TTL-valid entries, checks next 2
        p2 = candidates.refresh_steam_metadata(p1, NOW + timedelta(hours=1), fetch_fn=fake_fetch, budget=2)
        self.assertEqual(p2["provider_status"]["skipped_ttl"], 2)
        self.assertEqual(p2["provider_status"]["checked_ids"], 2)
        self.assertEqual(p2["refresh_state"]["cursor_id"], "3900000004")

        # Run 3: mocked HTTP 429 with Retry-After=900 halts without sleeping & sets retry_after_until
        hdrs = {"Retry-After": "900"}
        err_429 = HTTPError("https://api.steampowered.com", 429, "Too Many Requests", hdrs, io.BytesIO(b""))
        self.addCleanup(err_429.close)
        p3 = candidates.refresh_steam_metadata(p2, NOW + timedelta(hours=2), fetch_fn=lambda b: (_ for _ in ()).throw(err_429), budget=2)
        self.assertEqual(p3["provider_status"]["status"], "rate_limited")
        self.assertIsNotNone(p3["refresh_state"].get("retry_after_until"))

        # Run 4 (5 min later, still in cooldown): 0 requests made!
        called = []
        p4 = candidates.refresh_steam_metadata(p3, NOW + timedelta(hours=2, minutes=5), fetch_fn=lambda b: called.append(b) or {}, budget=2)
        self.assertEqual(called, [])
        self.assertEqual(p4["provider_status"]["status"], "rate_limited_cooldown")

        # Run 5 (after cooldown expires): provider 503 preserves prior verified subscribers=42 (never zeroed!)
        p5 = candidates.refresh_steam_metadata(
            p4, NOW + timedelta(hours=3),
            fetch_fn=lambda b: (_ for _ in ()).throw(OSError("Steam 503")),
            budget=2,
        )
        self.assertEqual(p5["provider_status"]["status"], "unavailable")
        self.assertTrue(all(row["steam_status"]["subscribers"] == 42 for row in p5["candidates"]))

    def test_downstream_reporting_compatibility_after_candidate_patch(self):
        # Ensure workshop_report_data.py and report_workshop.py still work unchanged with extended candidates schema
        candidates.update_candidates(self.root, NOW, network=False)
        latest = report_data.verify_snapshot_bundle(self.root, NOW)
        self.assertIsNotNone(latest["candidates"])
        res, md, _ = reporter.run_pipeline(self.root, mode="full_report", dry_run=True, commit_sha="a" * 40, now_utc=NOW, workflow_runs=[])
        self.assertTrue(res["valid"])
        self.assertIn("unconfirmed candidates excluded", md)

    def test_incremental_asset_fingerprinting_reuses_unchanged_files(self):
        asset_dir = self.root / "local_mod"
        asset_dir.mkdir()
        cfg = asset_dir / "config.cpp"
        cfg.write_text("class MTVM50_Rifle {};\n", encoding="utf-8")
        cache = self.root / "data" / "asset_fingerprint_cache.json"

        first = candidates.fingerprint_local_assets(cache, [asset_dir])
        self.assertEqual(first["last_run"], {"hashed": 1, "reused": 0})
        self.assertIn("MTVM50_Rifle", next(iter(first["files"].values()))["tokens"])

        second = candidates.fingerprint_local_assets(cache, [asset_dir])
        self.assertEqual(second["last_run"], {"hashed": 0, "reused": 1})

    def test_collection_tracker_tracks_3846433675_and_isolates_failures(self):
        fake_details = {
            "3846433675": {"result": 1, "consumer_app_id": 221100, "creator": "76561198000000099", "title": "Server Essentials", "subscriptions": 12, "views": 40, "favorited": 1},
            "3999999999": {"result": 1, "consumer_app_id": 221100, "creator": "76561198000000088", "title": "Other Collection", "subscriptions": 3, "views": 10, "favorited": 0},
        }
        fake_trees = {
            "3846433675": {"id": "3846433675", "result": 1, "child_ids": ["3842230025", "1559212036"]},
            "3999999999": {"id": "3999999999", "result": 1, "child_ids": ["3818579618"]},
        }
        snapshot = collections.collect(
            self.root,
            NOW,
            fetch_details_fn=lambda ids: {i: fake_details[i] for i in ids if i in fake_details},
            fetch_collection_fn=lambda ids: {i: fake_trees[i] for i in ids if i in fake_trees},
            discover_fn=lambda originals: ({"3999999999"}, []),
        )
        self.assertEqual(snapshot["totals"]["verified_mtvm_collections"], 2)
        self.assertEqual(snapshot["totals"]["unique_original_mods_in_collections"], 2)
        self.assertIn("3842230025", snapshot["by_original_mod"])

        with patch.object(collections, "fetch_collection_details", side_effect=OSError("Steam unavailable")):
            degraded = collections.collect(
                self.root,
                NOW,
                fetch_details_fn=lambda ids: (_ for _ in ()).throw(OSError("Steam down")),
                discover_fn=lambda originals: (set(), ["timeout"]),
            )
        self.assertEqual(degraded["provider_status"]["status"], "unavailable")
        self.assertEqual(len(degraded["collections"]), 2)


if __name__ == "__main__":
    unittest.main()
