import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from scripts import collect_portfolio as portfolio

ROOT = Path(__file__).resolve().parents[2]


class CoordinatedCollectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        shutil.copytree(ROOT / "data", self.data)
        self.latest = portfolio.repacks.read_json(self.data / "latest.json")
        baseline = portfolio.repacks.read_json(self.data / "repack_audit_baseline.json")
        (self.data / "repack_registry.json").write_text(json.dumps({"packs": baseline["packs"]}), encoding="utf-8")
        self.registry = portfolio.repacks.registry(self.data, {row["id"] for row in self.latest["items"]})
        history = portfolio.repacks.history_rows(self.data)
        self.old_repack = history[-1] if history else baseline
        previous_times = [portfolio.workshop.timestamp(frame["collected_at"]) for frame in
                          (self.latest, self.old_repack) if "collected_at" in frame]
        self.started = (max(previous_times).astimezone(portfolio.LOCAL) + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0).astimezone(portfolio.timezone.utc)
        self.details = {}
        for group, creator in (
            (self.latest["items"], portfolio.workshop.CREATOR),
            (baseline["packs"], "76561198000000003"),
        ):
            for row in group:
                self.details[row["id"]] = {
                    "result": 1, "consumer_app_id": portfolio.workshop.APP_ID, "creator": creator,
                    "title": row["title"],
                    **{key: row[metric] for metric, key in portfolio.workshop.COUNTS.items()},
                }

    def discover(self):
        return {row["id"] for row in self.latest["items"]}

    def collect(self, run_id="test-run", trigger="workflow_dispatch", delay=0, *, fresh=False):
        started = self.started + timedelta(seconds=delay)
        with patch.object(portfolio, "now_utc", return_value=started + timedelta(seconds=1)):
            return portfolio.collect(self.root, started, run_id, trigger, fresh=fresh)

    def fetch(self, ids):
        return {item_id: self.details[item_id] for item_id in ids}

    def files(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_one_request_shared_metadata_and_deduplicated_totals(self):
        with (
            patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover),
            patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch) as fetch,
        ):
            summary = self.collect()
        fetch.assert_called_once_with(sorted(self.discover() | self.registry.keys()))
        direct = portfolio.repacks.read_json(self.data / "latest.json")
        repacks = portfolio.repacks.history_rows(self.data)[-1]
        for key in ("collection_run_id", "collection_slot"):
            self.assertEqual(direct[key], repacks[key])
            self.assertEqual(direct[key], summary[key])
        self.assertEqual(direct["collected_at"], repacks["collected_at"])
        totals = summary["deduplicated_combined"]["totals"]
        pack_subs = sum(row["subscribers"] for row in repacks["packs"])
        self.assertEqual(totals["subscribers"], direct["totals"]["subscribers"] + pack_subs)
        self.assertEqual(summary["indirect"]["totals"]["subscribers"], pack_subs)
        self.assertEqual(summary["deduplicated_combined"]["listing_count"], len(self.details))
        self.assertIsNone(summary["deduplicated_combined"]["unique_people"])
        self.assertGreater(sum(row["indirect_subscribers"] for row in summary["mods"]), pack_subs)
        self.assertIn("[Original growth and charts]", (self.root / "reports/combined.md").read_text(encoding="utf-8"))
        self.assertTrue((self.root / "reports/milestones.svg").exists())

    def test_new_manual_dispatch_overrides_slot_but_retry_skips_both(self):
        with (
            patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover) as discover,
            patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch) as fetch,
        ):
            first = self.collect("initial-schedule", "schedule")
            saved = self.files()
            self.assertIsNone(self.collect("retry-schedule", "schedule", delay=12 * 60))
            self.assertEqual(self.files(), saved)
            second = self.collect("manual-refresh", delay=13 * 60, fresh=True)
            self.assertIsNone(self.collect("manual-refresh", delay=14 * 60, fresh=True))
            self.assertIsNone(self.collect("fallback-after-manual", "schedule", delay=40 * 60))
        self.assertEqual(discover.call_count, 2)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(first["collection_slot"], second["collection_slot"])
        self.assertNotEqual(first["direct"]["collected_at"], second["direct"]["collected_at"])
        self.assertEqual(
            portfolio.repacks.history_rows(self.data)[-1]["collection_run_id"], "manual-refresh"
        )

    def test_six_hour_slots_deduplicate_and_publish_next(self):
        with (patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover),
              patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch) as fetch):
            first = self.collect("primary", "schedule")
            self.assertEqual(first["collection_slot"], portfolio.workshop.utc_stamp(self.started - timedelta(minutes=5)))
            saved = self.files()
            self.assertIsNone(self.collect("fallback", "schedule", delay=40 * 60))
            self.assertEqual(saved, self.files())
            fetch.assert_called_once()
            following = self.collect("next", "schedule", delay=343 * 60)
            self.assertEqual(following["collection_slot"], portfolio.workshop.utc_stamp(self.started + timedelta(minutes=355)))
            saved = self.files()
            self.assertIsNone(self.collect("next-delayed", "schedule", delay=360 * 60))
            self.assertEqual(saved, self.files())
            self.assertEqual(fetch.call_count, 2)

    def test_failed_scheduled_attempt_leaves_slot_retryable(self):
        with (patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover),
              patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch)):
            saved = self.files()
            with patch.object(portfolio, "write_pair", side_effect=OSError("not published")):
                with self.assertRaises(OSError):
                    self.collect("primary", "schedule")
            self.assertEqual(saved, self.files())
            self.assertEqual(self.collect("retry", "schedule", delay=40 * 60)["collection_run_id"], "retry")

    def test_confirmed_unavailability_and_recovery(self):
        from scripts.workshop_report_data import verify_snapshot_bundle
        key = next(iter(self.registry))
        original = self.details[key]
        with (patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover),
              patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch) as fetch):
            self.collect()
            registry = (self.data / "repack_registry.json").read_bytes()
            self.details[key] = {"publishedfileid": key, "result": 9}
            partial = self.collect("scheduled", "schedule", delay=3600)
            fetch.assert_called_with([key])
            self.assertIn(key, partial["indirect"]["unavailable"])
            self.assertEqual(partial["indirect"]["listing_count"], len(self.registry) - 1)
            self.assertEqual(partial["deduplicated_combined"]["coverage"], "partial")
            self.assertEqual(registry, (self.data / "repack_registry.json").read_bytes())
            bundle = verify_snapshot_bundle(self.root, self.started + timedelta(seconds=3610))
            self.assertTrue(bundle["valid"], bundle.get("errors"))
            self.assertIsNone(bundle["repack_delta"])
            self.assertIn("Partial coverage", (self.root / "reports/repacks.md").read_text("utf8"))
            from scripts.report_workshop import run_pipeline
            result, report, payload = run_pipeline(
                self.root, mode="full_report", render_only=True, workflow_runs=[],
                now_utc=self.started + timedelta(seconds=3610), commit_sha="a" * 40,
            )
            self.assertTrue(result["valid"])
            self.assertIn("Partial coverage", report)
            self.assertIn("Partial coverage", (self.root / "reports/detailed.md").read_text("utf8"))
            self.assertIn("Partial repack coverage", json.dumps(payload))
            self.details[key] = original
            restored = self.collect("restored", delay=3700)
            self.assertEqual(restored["indirect"]["listing_count"], len(self.registry))
            self.assertIsNone(verify_snapshot_bundle(self.root, self.started + timedelta(seconds=3710))["repack_delta"])

    def test_unavailable_retry_cannot_hide_a_provider_outage(self):
        key = next(iter(self.registry))
        bad = {key: {"publishedfileid": key, "result": 15}}
        with patch.object(portfolio.workshop, "fetch_details", return_value=bad):
            with self.assertRaisesRegex(ValueError, "No confirmed repack"):
                portfolio.checked_repacks({key: []}, bad.copy(), {key: self.started})
        with patch.object(portfolio.workshop, "fetch_details", side_effect=OSError("timeout")):
            with self.assertRaises(OSError):
                portfolio.checked_repacks(self.registry, self.details | bad, {key: self.started})
        with patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch):
            rows, unavailable = portfolio.checked_repacks(self.registry, self.details | bad, {key: self.started})
            self.assertFalse(unavailable)
            self.assertEqual(len(rows), len(self.registry))

    def test_fast_manual_and_six_hour_schedule(self):
        workflow = (ROOT / ".github/workflows/workshop-tracker.yml").read_text("utf8")
        self.assertEqual(workflow.count("- cron:"), 1)
        self.assertEqual(workflow.count("steps.primary.outputs.collected == 'true'"), 5)
        self.assertIn("github.event_name == 'schedule' || inputs.deep_scan", workflow)
        self.assertIn("default: false", workflow.split("deep_scan:", 1)[1].split("notify:", 1)[0])
        self.assertIn("collect_servers $FRESH &", workflow)
        self.assertLess(workflow.index('wait "$server_pid"'), workflow.index("--render-only"))

    def test_partial_failure_preserves_last_verified_files(self):
        with (
            patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover),
            patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch),
        ):
            self.collect()
            saved = self.files()
            for item_id in (next(iter(self.registry)), self.latest["items"][0]["id"]):
                with self.subTest(failed_id=item_id):
                    self.details[item_id]["result"] = 9
                    with self.assertRaises(ValueError):
                        self.collect("bad-run", delay=60)
                    self.assertEqual(self.files(), saved)
                    self.details[item_id]["result"] = 1
            with patch.object(portfolio, "render_reports", side_effect=OSError("chart failed")):
                with self.assertRaises(OSError):
                    self.collect("render-failed", delay=120)
            self.assertEqual(self.files(), saved)

    def test_partial_legacy_slot_still_runs_and_preserves_historical_bytes(self):
        latest_path = self.data / "latest.json"
        evidence = [self.data / "repack_registry.json", self.data / "repack_audit_baseline.json"]
        evidence_bytes = [path.read_bytes() for path in evidence]
        old_history = (self.data / "history.jsonl").read_bytes()
        old_repack_history = self.data / "repack_history.jsonl"
        prior_repack_bytes = old_repack_history.read_bytes() if old_repack_history.exists() else b""
        self.latest["collection_slot"] = portfolio.workshop.utc_stamp(portfolio.workshop.hourly_slot(self.started))
        latest_path.write_text(json.dumps(self.latest), encoding="utf-8")
        with (
            patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover),
            patch.object(portfolio.workshop, "fetch_details", side_effect=self.fetch),
        ):
            result = self.collect("scheduled-recovery", "schedule")
        self.assertEqual(result["collection_run_id"], "scheduled-recovery")
        self.assertTrue((self.data / "history.jsonl").read_bytes().startswith(old_history))
        self.assertTrue(old_repack_history.read_bytes().startswith(prior_repack_bytes))
        self.assertEqual([path.read_bytes() for path in evidence], evidence_bytes)

    def test_preserves_distinct_receipts_when_batches_finish_at_different_times(self):
        direct_at = self.started + timedelta(seconds=3)
        repack_at = self.started + timedelta(seconds=8)
        receipts = dict.fromkeys(self.discover(), direct_at) | dict.fromkeys(self.registry, repack_at)
        with (
            patch.object(portfolio.workshop, "discover_ids", side_effect=self.discover),
            patch.object(portfolio, "fetch_with_receipts", return_value=(self.details, receipts)),
        ):
            result = self.collect()
        self.assertEqual(result["direct"]["collected_at"], portfolio.workshop.utc_stamp(direct_at))
        self.assertEqual(result["indirect"]["collected_at"], portfolio.workshop.utc_stamp(repack_at))

    def test_partitions_large_portfolios_into_nonoverlapping_batches(self):
        ids = {str(n) for n in range(1, 102)}
        with patch.object(
            portfolio.workshop, "fetch_details", side_effect=lambda batch: dict.fromkeys(batch)
        ) as fetch:
            details, receipts = portfolio.fetch_with_receipts(ids)
        batches = [set(call.args[0]) for call in fetch.call_args_list]
        self.assertEqual(sorted(map(len, batches)), [1, 50, 50])
        self.assertEqual(set(details), ids)
        self.assertEqual(set(receipts), ids)
