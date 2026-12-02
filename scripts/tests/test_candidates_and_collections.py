import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import collect_candidates as candidates
from scripts import collect_collections as collections

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 2, 2, 0, tzinfo=timezone.utc)


class CandidateAndCollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(ROOT / "data", self.root / "data")

    def test_seeded_candidates_preserve_all_7_and_reject_confirmed_overlap(self):
        payload = candidates.read_json(self.root / "data" / "repack_candidates.json")
        pack_ids = {row["id"] for row in candidates.read_json(self.root / "data" / "repack_registry.json")["packs"]}
        original_ids = {row["id"] for row in candidates.read_json(self.root / "data" / "latest.json")["items"]}
        candidates.validate_candidates(payload, original_ids, pack_ids)
        ids_and_names = {row.get("id") or row.get("source_identifier") for row in payload["candidates"]}
        for expected in ("3843169967", "3843751597", "3585422263", "3615825777", "3693133519", "3703009990", "AwakeningProcedure"):
            self.assertIn(expected, ids_and_names)
        self.assertFalse(pack_ids & {row["id"] for row in payload["candidates"] if row.get("id")})

        # Importing evidence updates candidate safely without touching repack_registry.json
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

        # Transient failure must preserve existing snapshot without raising!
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
