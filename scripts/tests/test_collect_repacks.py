import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import collect_repacks as repacks


class RepackCollectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        source = Path(__file__).resolve().parents[2] / "data"
        for name in ("repack_audit_baseline.json", "repack_registry.json", "latest.json"):
            shutil.copyfile(source / name, self.data / name)
        self.report = self.data / "repacks.md"
        self.history = self.data / "repack_history.jsonl"
        baseline = repacks.read_json(self.data / "repack_audit_baseline.json")
        self.details = {
            pack["id"]: {
                "result": 1, "creator": "76561198000000003", "consumer_app_id": 221100,
                "title": pack["title"], "subscriptions": pack["subscribers"],
                "views": pack["visitors"], "favorited": pack["favorites"],
            }
            for pack in baseline["packs"]
        }

    def collect_at(self, hour):
        with patch.object(repacks, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 29, hour, 50, tzinfo=timezone.utc)
            repacks.update(self.data, self.report)

    def test_portfolio_deduplicates_packs_and_keeps_per_mod_counts(self):
        with patch.object(repacks, "fetch_details") as fetch:
            repacks.update(self.data, self.report, baseline_only=True)
        fetch.assert_not_called()
        self.assertFalse(self.history.exists())
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("402 confirmed-pack subscriptions", report)
        self.assertIn("7 measured packs", report)
        self.assertRegex(report, r"id=3842450523\) \| [0-9,]+ \| 5 \| 362 \|")
        self.assertRegex(report, r"id=3842230025\) \| [0-9,]+ \| 5 \| 390 \|")
        self.assertRegex(report, r"id=3818579618\) \| [0-9,]+ \| 0 \| 0 \|")

    def test_same_slot_retry_and_failed_lookup_keep_complete_history(self):
        with patch.object(repacks, "fetch_details", return_value=self.details) as fetch:
            self.collect_at(18)
            self.collect_at(18)
        fetch.assert_called_once()
        saved = self.history.read_text(encoding="utf-8")
        self.assertEqual(len(saved.splitlines()), 1)

        self.details["3760914787"]["result"] = 9
        with patch.object(repacks, "fetch_details", return_value=self.details):
            self.collect_at(19)
        self.assertEqual(self.history.read_text(encoding="utf-8"), saved)
        self.assertIn("Stale repack data", self.report.read_text(encoding="utf-8"))

        self.details["3760914787"].update(result=1, subscriptions=306)
        with patch.object(repacks, "fetch_details", return_value=self.details):
            self.collect_at(19)
        snapshots = [json.loads(line) for line in self.history.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(snapshots), 2)
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("401 confirmed-pack subscriptions", report)
        self.assertIn("**Portfolio repack change** · -1 subscriptions", report)
        self.assertNotIn("Stale repack data", report)

    def test_registry_rejects_duplicates_and_original_listings(self):
        registry_path = self.data / "repack_registry.json"
        settings = repacks.read_json(registry_path)
        first = settings["packs"][0]
        cases = [[first, first], [{**first, "id": "3818579618"}]]
        for packs in cases:
            with self.subTest(packs=packs):
                registry_path.write_text(json.dumps({"packs": packs}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    repacks.registry(self.data, {"3818579618"})

    def test_added_pack_does_not_appear_as_growth(self):
        self.assertEqual(repacks.subscription_delta({"1": 2, "2": 20}, {"1": 1}), "—")
        self.assertEqual(repacks.subscription_delta({"1": 2}, {"1": 1}), "+1")
