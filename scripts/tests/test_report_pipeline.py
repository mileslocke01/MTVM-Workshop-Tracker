import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import report_workshop as reporter
from scripts import workshop_report_data as data_mod
from scripts.collect_workshop import timestamp, utc_stamp

ROOT = Path(__file__).resolve().parents[2]


class ReportingPipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(ROOT / "data", self.root / "data")
        shutil.copytree(ROOT / "reports", self.root / "reports")
        latest = json.loads((self.root / "data" / "latest.json").read_text(encoding="utf-8"))
        self.latest_when = timestamp(latest["collected_at"])
        # Pick a scheduled window inside [-10m, +4h] near latest_when if needed or exact fresh window <= 2h
        self.fresh_now = self.latest_when + timedelta(minutes=15)

    def test_verify_snapshot_bundle_enforces_alignment_creator_ids_and_sums(self):
        bundle = data_mod.verify_snapshot_bundle(self.root, self.fresh_now)
        self.assertTrue(bundle["valid"], bundle["errors"])

        # Corrupt summary run ID -> must fail verification
        summary_path = self.root / "reports" / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["collection_run_id"] = "mismatch-id"
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        bad = data_mod.verify_snapshot_bundle(self.root, self.fresh_now)
        self.assertFalse(bad["valid"])
        self.assertTrue(any("collection_run_id" in err for err in bad["errors"]))

    def test_server_freshness_is_independent_up_to_4_hours(self):
        srv_path = self.root / "data" / "servers" / "latest.json"
        srv = json.loads(srv_path.read_text(encoding="utf-8"))
        # Server collected 3 hours before latest direct snapshot, but within 4h of now -> fresh_direct_older_server
        srv_when = self.latest_when - timedelta(minutes=30)
        srv["collected_at"] = utc_stamp(srv_when)
        srv["fresh_until"] = utc_stamp(srv_when + timedelta(hours=4))
        srv_path.write_text(json.dumps(srv), encoding="utf-8")
        now = self.latest_when + timedelta(minutes=10)
        bundle = data_mod.verify_snapshot_bundle(self.root, now)
        self.assertTrue(bundle["valid"])
        self.assertFalse(bundle["direct_stale"])
        self.assertFalse(bundle["server_stale"])
        self.assertTrue(bundle["server_older_than_direct"])
        status = data_mod.classify_run_status(bundle, now)
        self.assertEqual(status["dataset_status"], "fresh_direct_older_server")

    def test_classify_run_status_distinguishes_all_workflow_and_freshness_states(self):
        bundle = data_mod.verify_snapshot_bundle(self.root, self.fresh_now)
        self.assertEqual(
            data_mod.classify_run_status(bundle, self.fresh_now, workflow_runs=[{"id": 1, "status": "queued", "created_at": utc_stamp(self.fresh_now)}])["primary_status"],
            "queued",
        )
        self.assertEqual(
            data_mod.classify_run_status(bundle, self.fresh_now, workflow_runs=[{"id": 2, "status": "completed", "conclusion": "failure", "created_at": utc_stamp(self.fresh_now)}])["primary_status"],
            "failed",
        )
        stale_now = self.latest_when + timedelta(hours=3)
        stale_bundle = data_mod.verify_snapshot_bundle(self.root, stale_now)
        self.assertEqual(data_mod.classify_run_status(stale_bundle, stale_now)["dataset_status"], "stale")

        state = {"last_delivered": {"collected_at": bundle["latest"]["collected_at"], "collection_run_id": bundle["latest"]["collection_run_id"]}}
        no_new = data_mod.classify_run_status(
            bundle,
            self.fresh_now,
            workflow_runs=[{"id": 3, "status": "completed", "conclusion": "success", "created_at": utc_stamp(self.fresh_now)}],
            delivery_state=state,
        )
        self.assertEqual(no_new["primary_status"], "succeeded_no_new_snapshot")

    def test_scheduled_notification_gating_rules_and_manual_override(self):
        bundle = data_mod.verify_snapshot_bundle(self.root, self.fresh_now)
        # 2026-12-01 22:00 NST = 2026-12-02T01:30:00Z; fresh latest_when ~ 01:12:47Z -> 2026-12-02T01:25:00Z is inside [-10m, +4h] window AND fresh!
        scheduled_now = self.latest_when + timedelta(minutes=12)
        state = {"schema_version": 1, "last_delivered": None, "history": []}

        # First scheduled check inside 10 PM NST window with real gains vs 12h baseline -> triggers
        decision = data_mod.evaluate_notification(bundle, state, "scheduled", scheduled_now)
        self.assertTrue(decision["send"])

        # Duplicate snapshot / duplicate slot -> suppressed
        latest = bundle["latest"]
        dup_state = {
            "schema_version": 1,
            "last_delivered": {
                "scheduled_slot_id": decision["slot_id"],
                "collected_at": latest["collected_at"],
                "collection_run_id": latest["collection_run_id"],
                "items_by_id": {row["id"]: row for row in latest["items"]},
                "totals": latest["totals"],
            },
            "history": [],
        }
        self.assertFalse(data_mod.evaluate_notification(bundle, dup_state, "scheduled", scheduled_now)["send"])

        # Trivial <5 visitor-only delta vs last_delivered -> suppressed
        minor_state = {
            "schema_version": 1,
            "last_delivered": {
                "scheduled_slot_id": "2026-12-01T10:00-NST",
                "collected_at": "2026-12-01T13:30:00Z",
                "collection_run_id": "older-run",
                "items_by_id": {
                    row["id"]: ({**row, "visitors": max(0, row["visitors"] - 2)} if idx == 0 else dict(row))
                    for idx, row in enumerate(latest["items"])
                },
                "totals": {**latest["totals"], "visitors": latest["totals"]["visitors"] - 2},
                "confirmed_repack_ids": [p["id"] for p in bundle["repack_latest"]["packs"]],
                "server_collected_at": bundle["server_latest"]["collected_at"],
                "server_either": bundle["server_latest"]["metrics"]["either"],
                "collection_adoption_ids": [c["id"] for c in bundle["collections"].get("collections", []) if c.get("matched_original_ids")],
            },
            "history": [],
        }
        trivial = data_mod.evaluate_notification(bundle, minor_state, "scheduled", scheduled_now)
        self.assertFalse(trivial["send"])
        self.assertEqual(trivial["reason"], "unchanged_or_trivial_visitor_delta")

        # Newly matched collection triggers scheduled delivery even with <5 visitors
        minor_state["last_delivered"]["collection_adoption_ids"] = []
        col_trigger = data_mod.evaluate_notification(bundle, minor_state, "scheduled", scheduled_now)
        self.assertTrue(col_trigger["send"])
        self.assertIn("collection_adoption_change", col_trigger["triggers"])

        # Stale snapshot: scheduled suppressed, manual renders with STALE warning!
        stale_now = self.latest_when + timedelta(hours=5)
        stale_bundle = data_mod.verify_snapshot_bundle(self.root, stale_now)
        self.assertFalse(data_mod.evaluate_notification(stale_bundle, state, "scheduled", stale_now)["send"])
        res, report_md, _ = reporter.run_pipeline(self.root, mode="manual", dry_run=True, commit_sha="a" * 40, now_utc=stale_now)
        self.assertTrue(res["decision"]["send"])
        self.assertIn("STALE DATA WARNING", report_md)

    def test_13_section_markdown_contains_all_required_sections_and_commit_urls(self):
        sha = "1234567890abcdef1234567890abcdef12345678"
        res, md, payload = reporter.run_pipeline(
            self.root,
            mode="full_report",
            dry_run=True,
            commit_sha=sha,
            now_utc=self.fresh_now,
            workflow_runs=[],
        )
        self.assertTrue(res["valid"])
        for heading in (
            "## 1. Overview",
            "## 2. Original mod statistics",
            "## 3. Conversion bands",
            "## 4. Historical tracker growth",
            "## 5. Author baseline comparison (Nov 23, 2026)",
            "## 6. Confirmed repacks",
            "## 7. Server adoption (independently timestamped)",
            "## 8. Collection adoption (Tracker D)",
            "## 9. Release and update timeline & benchmarks",
            "## 10. Milestones",
            "## 11. Performance highlights",
            "## 12. Coverage & verification status",
            "## 13. Pinned snapshot & report links",
        ):
            self.assertIn(heading, md)
        self.assertIn(f"raw.githubusercontent.com/{reporter.REPO}/{sha}/reports/overview.svg", md)
        self.assertIn("Green", md)
        self.assertIn("Blue", md)
        self.assertIn("BRP", md)
        self.assertIn("500 direct", md)
        self.assertIn("3846433675", md)
        self.assertIn("Top Shelf Development", md)
        self.assertIsNotNone(payload)


if __name__ == "__main__":
    unittest.main()
