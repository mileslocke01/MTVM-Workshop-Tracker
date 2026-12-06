import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import collect_repacks as repacks
from scripts import render_servers
from scripts import render_workshop
from scripts import report_workshop as reporter
from scripts import workshop_report_data as data_mod
from scripts.collect_workshop import APP_ID, CREATOR, hourly_slot, ratio, sums, utc_stamp

BRP = "3818579618"
MOD_ATTACH = "3842684301"
MOD_338 = "3843587482"
MOD_308 = "3842661346"
MOD_50 = "3842230025"
MOD_408 = "3842450523"
MOD_300PRC = "3843872999"
MOD_AMMO = "3843276988"
MOD_NEW = "3849990001"
PACK_1 = "3760914787"
COL_1 = "3846433675"


def make_item(item_id, name, *, subs, visitors, favs, peak=None, title=None, first_seen="2026-11-27T14:01:00Z", published="2026-10-12T15:47:29Z"):
    return {
        "name": name,
        "id": item_id,
        "title": title or name,
        "subscribers": subs,
        "visitors": visitors,
        "favorites": favs,
        "conversion_pct": ratio(subs, visitors),
        "subscriber_peak": peak if peak is not None else subs,
        "delta_subscribers": 0,
        "delta_visitors": 0,
        "delta_favorites": 0,
        "first_seen_at": first_seen,
        "is_new": False,
        "published_at": published,
        "steam_updated_at": published,
        "initial_counts": {"subscribers": max(0, subs - 2), "visitors": max(0, visitors - 10), "favorites": max(0, favs - 1)},
    }


def make_snapshot(when_utc, run_id, items, *, trigger="schedule"):
    slot = hourly_slot(when_utc)
    return {
        "collected_at": utc_stamp(when_utc),
        "collected_at_local": when_utc.astimezone(data_mod.LOCAL).isoformat(),
        "reporting_timezone": "America/St_Johns",
        "source": "Steam Workshop API",
        "creator_steamid": CREATOR,
        "app_id": APP_ID,
        "collection_slot": utc_stamp(slot),
        "collection_trigger": trigger,
        "collection_run_id": run_id,
        "discovery": {"status": "ok", "listed_items": len(items), "unlisted_tracked_ids": [], "excluded_candidate_ids": []},
        "items": items,
        "totals": sums(items),
    }


def make_repack_snapshot(when_utc, run_id, packs):
    slot = hourly_slot(when_utc)
    return {
        "collected_at": utc_stamp(when_utc),
        "collected_at_local": when_utc.astimezone(data_mod.LOCAL).isoformat(),
        "collection_slot": utc_stamp(slot),
        "collection_run_id": run_id,
        "source": "Steam Workshop API",
        "packs": packs,
    }


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_fixture_workspace(root, collected_at_utc, *, run_id="fixture-run-2", items_delta=(2, 10, 1)):
    """Create a fully self-contained, deterministic workspace with zero reliance on live repo data."""
    data = root / "data"
    reports = root / "reports"
    data.mkdir(parents=True, exist_ok=True)
    reports.mkdir(parents=True, exist_ok=True)

    t0 = collected_at_utc - timedelta(days=4)
    t_12h = collected_at_utc - timedelta(hours=12)
    t_prev = collected_at_utc - timedelta(hours=4)
    t0_stamp = utc_stamp(t0)
    reported_day = (t0 - timedelta(days=4)).astimezone(data_mod.LOCAL).date().isoformat()

    # Portfolio sums >300 (next target 500 direct), BRP leads at 57 (<100), covers all 4 conversion bands & <30 visitors
    d_sub, d_vis, d_fav = items_delta
    base_items = [
        make_item(BRP, "BRP", subs=55, visitors=200, favs=6, peak=55, title="Budget Rifle Pack - 1.30.5", first_seen=t0_stamp),
        make_item(MOD_ATTACH, "MTVM Attachments", subs=53, visitors=134, favs=6, peak=53, first_seen=t0_stamp, published="2026-06-19T20:31:00Z"),
        make_item(MOD_338, "MTVM338", subs=48, visitors=120, favs=8, peak=48, first_seen=t0_stamp, published="2026-06-21T12:50:00Z"),
        make_item(MOD_308, "MTVM308", subs=46, visitors=95, favs=5, peak=46, first_seen=t0_stamp, published="2026-06-19T19:23:00Z"),
        make_item(MOD_50, "MTVM50", subs=34, visitors=96, favs=2, peak=34, first_seen=t0_stamp, published="2026-06-18T22:01:00Z"),
        make_item(MOD_300PRC, "MTVM300PRC", subs=32, visitors=59, favs=4, peak=32, first_seen=t0_stamp, published="2026-06-21T22:20:00Z"),
        make_item(MOD_408, "MTVM408", subs=32, visitors=135, favs=7, peak=32, first_seen=t0_stamp, published="2026-06-19T11:03:00Z"),
        make_item(MOD_AMMO, "MTVM Ammo", subs=28, visitors=66, favs=4, peak=28, first_seen=t0_stamp, published="2026-06-21T00:11:00Z"),
        make_item(MOD_NEW, "MTVM Bevs", subs=8, visitors=18, favs=1, peak=8, first_seen=utc_stamp(t_prev), published="2026-06-26T10:14:00Z"),
    ]
    curr_items = [
        make_item(BRP, "BRP", subs=55 + d_sub, visitors=200 + d_vis, favs=6 + d_fav, peak=55 + d_sub, title="Budget Rifle Pack - 1.30.6", first_seen=t0_stamp),
        make_item(MOD_ATTACH, "MTVM Attachments", subs=53, visitors=134, favs=6, peak=53, first_seen=t0_stamp, published="2026-06-19T20:31:00Z"),  # 39.6% Blue
        make_item(MOD_338, "MTVM338", subs=48, visitors=120, favs=8, peak=48, first_seen=t0_stamp, published="2026-06-21T12:50:00Z"),
        make_item(MOD_308, "MTVM308", subs=46, visitors=95, favs=5, peak=46, first_seen=t0_stamp, published="2026-06-19T19:23:00Z"),
        make_item(MOD_50, "MTVM50", subs=40, visitors=98, favs=2, peak=40, first_seen=t0_stamp, published="2026-06-18T22:01:00Z"),  # 40.8% Green
        make_item(MOD_300PRC, "MTVM300PRC", subs=32, visitors=59, favs=4, peak=32, first_seen=t0_stamp, published="2026-06-21T22:20:00Z"),
        make_item(MOD_408, "MTVM408", subs=32, visitors=135, favs=7, peak=32, first_seen=t0_stamp, published="2026-06-19T11:03:00Z"),  # 23.7% Red
        make_item(MOD_AMMO, "MTVM Ammo", subs=28, visitors=66, favs=4, peak=28, first_seen=t0_stamp, published="2026-06-21T00:11:00Z"),
        make_item(MOD_NEW, "MTVM Bevs", subs=8, visitors=22, favs=1, peak=8, first_seen=utc_stamp(t_prev), published="2026-06-26T10:14:00Z"),  # 36.4% Blue + <30v
    ]

    snap_0 = make_snapshot(t0, "fixture-base", base_items, trigger="schedule")
    snap_12h = make_snapshot(t_12h, "fixture-12h", base_items, trigger="schedule")
    # Update BRP title already in snap_prev so subsequent trivial-visitor checks don't see an unrecorded version jump
    prev_items = [
        ({**row, "title": "Budget Rifle Pack - 1.30.6"} if row["id"] == BRP else row)
        for row in base_items
    ]
    snap_prev = make_snapshot(t_prev, "fixture-prev", prev_items, trigger="schedule")
    snap_curr = make_snapshot(collected_at_utc, run_id, curr_items, trigger="schedule")

    write_json(data / "baseline.json", snap_0)
    write_json(data / "latest.json", snap_curr)
    (data / "history.jsonl").write_text(
        "".join(json.dumps(s, separators=(",", ":")) + "\n" for s in (snap_0, snap_12h, snap_prev, snap_curr)),
        encoding="utf-8",
    )

    write_json(data / "reported_history.json", {
        "source": data_mod.REPORTED_SOURCE,
        "reporting_timezone": "America/St_Johns",
        "observations": [{
            "date": reported_day,
            "period": "morning",
            "mods": 2,
            "totals": {"subscribers": 63, "visitors": 240, "favorites": 10},
            "subscribers_by_id": {BRP: 52, MOD_50: 11},
        }],
        "events": [{"date": reported_day, "label": "Major updates"}],
    })
    write_json(data / "update_benchmarks.json", [{
        "label": "November 27 update baseline",
        "baseline_at": utc_stamp(t0),
        "ids": [MOD_408, MOD_50],
    }])

    packs = [{"id": PACK_1, "title": "M_Pak_Weapons", "original_ids": [MOD_408, MOD_50], "subscribers": 300, "visitors": 100, "favorites": 0}]
    write_json(data / "repack_registry.json", {"packs": [{"id": PACK_1, "title": "M_Pak_Weapons", "original_ids": [MOD_408, MOD_50]}]})
    write_json(data / "repack_audit_baseline.json", {"observed_on": "2026-11-29", "packs": packs})
    rp_prev = make_repack_snapshot(t_prev, "fixture-prev", packs)
    rp_curr = make_repack_snapshot(collected_at_utc, run_id, packs)
    (data / "repack_history.jsonl").write_text(
        "".join(json.dumps(s, separators=(",", ":")) + "\n" for s in (rp_prev, rp_curr)),
        encoding="utf-8",
    )

    write_json(data / "repack_candidates.json", {
        "schema_version": 1,
        "provider_status": {"status": "ok"},
        "candidates": [
            {"id": None, "title": "Top Shelf Development", "source_identifier": "AwakeningProcedure", "status": "Shared asset match", "suspected_original_ids": [MOD_50], "overlap": {"matched_assets": 1, "total_assets": 64, "percent": 1.6}}
        ],
    })
    write_json(data / "collections.json", {
        "schema_version": 1,
        "tracked_collection_ids": [COL_1],
        "collected_at": utc_stamp(collected_at_utc),
        "collected_at_local": collected_at_utc.astimezone(data_mod.LOCAL).isoformat(),
        "fresh_until": utc_stamp(collected_at_utc + timedelta(hours=6)),
        "provider_status": {"status": "ok"},
        "totals": {"collection_count": 1, "verified_mtvm_collections": 1, "unique_original_mods_in_collections": 2},
        "collections": [{
            "id": COL_1,
            "title": "AGN Dayz",
            "item_count": 42,
            "matched_original_ids": [MOD_50, MOD_408],
            "matched_original_names": ["MTVM50", "MTVM408"],
            "discovery_source": "manual_seed",
        }],
        "by_original_mod": {MOD_50: [COL_1], MOD_408: [COL_1]},
    })

    srv_summary = {
        "collected_at": utc_stamp(collected_at_utc),
        "collected_at_local": collected_at_utc.astimezone(data_mod.LOCAL).isoformat(),
        "fresh_until": utc_stamp(collected_at_utc + timedelta(hours=4)),
        "collection_run_id": run_id,
        "coverage_complete": True,
        "metrics": {"direct": 4, "indirect": 3, "either": 7, "both": 0, "online_confirmed": 2, "population": 12, "capacity": 200},
        "changes": {"added_installations": [], "removed_installations": []},
        "mods": [],
        "servers": [],
        "growth": {},
    }
    write_json(data / "servers" / "latest.json", srv_summary)
    (data / "servers" / "history.jsonl").write_text(json.dumps(srv_summary) + "\n", encoding="utf-8")

    # Render summary.json, latest.md, combined.json, servers_summary.json, and SVGs cleanly from deterministic data
    render_workshop.render_reports(data, reports)
    combined = {
        "collection_run_id": run_id,
        "collection_slot": snap_curr["collection_slot"],
        "collection_trigger": snap_curr["collection_trigger"],
        "reporting_timezone": "America/St_Johns",
        "fresh_until": utc_stamp(collected_at_utc + timedelta(hours=2)),
        "direct": {"collected_at": snap_curr["collected_at"], "collected_at_local": snap_curr["collected_at_local"], "listing_count": len(curr_items), "totals": snap_curr["totals"]},
        "indirect": {"collected_at": rp_curr["collected_at"], "collected_at_local": rp_curr["collected_at_local"], "listing_count": len(packs), "totals": sums(packs)},
        "deduplicated_combined": {"deduplication_key": "workshop_listing_id", "listing_count": len(curr_items) + len(packs), "totals": sums(curr_items + packs)},
        "mods": [],
    }
    write_json(reports / "combined.json", combined)
    (reports / "combined.md").write_text("# MTVM Workshop portfolio\n\n[Original growth and charts](latest.md)\n", encoding="utf-8")
    render_servers.render_reports(
        reports, srv_summary, [srv_summary], {"DZSA Launcher": {"status": "available", "source_url": "https://dayzsalauncher.com"}}, [],
        collected_at_utc, {BRP: "BRP"}, {}, combined_root=reports,
    )
    write_json(data / "delivery_state.json", {"schema_version": 1, "last_delivered": None, "history": []})
    return snap_curr, packs, srv_summary


class ReportingPipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # Fixed baseline collected cleanly at 13:20 UTC (09:50 AM NST) on Dec 1, 2026
        self.collected_at = datetime(2026, 12, 1, 13, 20, 0, tzinfo=timezone.utc)
        self.fresh_now = datetime(2026, 12, 1, 13, 35, 0, tzinfo=timezone.utc)  # 10:05 AM NST
        self.latest, self.packs, self.srv_summary = build_fixture_workspace(self.root, self.collected_at)

    def test_verify_snapshot_bundle_enforces_alignment_creator_ids_and_sums(self):
        bundle = data_mod.verify_snapshot_bundle(self.root, self.fresh_now)
        self.assertTrue(bundle["valid"], bundle["errors"])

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
        # Server collected 3 hours before direct snapshot, checked 10m after direct -> <4h valid AND older than direct
        srv_when = self.collected_at - timedelta(hours=3)
        srv["collected_at"] = utc_stamp(srv_when)
        srv["fresh_until"] = utc_stamp(srv_when + timedelta(hours=4))
        srv_path.write_text(json.dumps(srv), encoding="utf-8")
        now = self.collected_at + timedelta(minutes=10)
        bundle = data_mod.verify_snapshot_bundle(self.root, now)
        self.assertTrue(bundle["valid"])
        self.assertFalse(bundle["direct_stale"])
        self.assertFalse(bundle["server_stale"])
        self.assertTrue(bundle["server_older_than_direct"])
        self.assertEqual(data_mod.classify_run_status(bundle, now)["dataset_status"], "fresh_direct_older_server")

    def test_reporting_run_uses_verified_dataset_status_while_conclusion_is_pending(self):
        bundle = data_mod.verify_snapshot_bundle(self.root, self.fresh_now)
        for status in ("queued", "in_progress"):
            with self.subTest(status=status):
                runs = [{"id": 9, "status": "queued"}, {"id": 8, "status": status}]
                result = data_mod.classify_run_status(bundle, self.fresh_now, workflow_runs=runs, current_run_id="8")
                self.assertEqual(result["workflow_status"], "in_progress")
                self.assertEqual(result["primary_status"], result["dataset_status"])
                self.assertIn("Run 8", result["workflow_detail"])
                self.assertIn("pending", result["workflow_detail"])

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
        stale_now = self.collected_at + timedelta(hours=3)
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

    def test_scheduled_notification_gating_independent_of_collection_clock_across_nst_and_ndt(self):
        # 1) Collection ran OUTSIDE scheduled report window (08:51 AM NST = 12:21 UTC, mirroring Run #46):
        #    - At collection time (12:25Z), scheduled notify MUST be suppressed (outside_scheduled_window)
        #    - Later inside 10:00 AM NST window (13:37Z, <2h fresh), scheduled notify MUST trigger!
        off_window_dir = self.root / "off_window"
        build_fixture_workspace(off_window_dir, datetime(2026, 12, 2, 12, 21, 0, tzinfo=timezone.utc))
        bundle_off = data_mod.verify_snapshot_bundle(off_window_dir, datetime(2026, 12, 2, 12, 25, 0, tzinfo=timezone.utc))
        empty_state = {"schema_version": 1, "last_delivered": None, "history": []}

        suppressed_early = data_mod.evaluate_notification(bundle_off, empty_state, "scheduled", datetime(2026, 12, 2, 12, 25, 0, tzinfo=timezone.utc))
        self.assertFalse(suppressed_early["send"])
        self.assertEqual(suppressed_early["reason"], "outside_scheduled_window")

        nst_morning_now = datetime(2026, 12, 2, 13, 37, 0, tzinfo=timezone.utc)  # 10:07 AM NST (<2h after 12:21Z)
        bundle_nst = data_mod.verify_snapshot_bundle(off_window_dir, nst_morning_now)
        triggered_nst = data_mod.evaluate_notification(bundle_nst, empty_state, "scheduled", nst_morning_now)
        self.assertTrue(triggered_nst["send"])
        self.assertEqual(triggered_nst["slot_id"], "2026-12-02T10:00-NST")

        # 2) Verify NST evening (10 PM NST = 01:37 UTC) and NDT morning/evening (12:37 / 00:37 UTC)
        for col_dt, check_dt, expected_slot in (
            (datetime(2026, 12, 2, 1, 20, tzinfo=timezone.utc), datetime(2026, 12, 2, 1, 37, tzinfo=timezone.utc), "2026-12-01T22:00-NST"),
            (datetime(2026, 7, 15, 12, 20, tzinfo=timezone.utc), datetime(2026, 7, 15, 12, 37, tzinfo=timezone.utc), "2026-07-15T10:00-NDT"),
            (datetime(2026, 7, 16, 0, 20, tzinfo=timezone.utc), datetime(2026, 7, 16, 0, 37, tzinfo=timezone.utc), "2026-07-15T22:00-NDT"),
        ):
            with self.subTest(expected_slot=expected_slot):
                sub_dir = self.root / expected_slot.replace(":", "_")
                build_fixture_workspace(sub_dir, col_dt)
                b = data_mod.verify_snapshot_bundle(sub_dir, check_dt)
                dec = data_mod.evaluate_notification(b, empty_state, "scheduled", check_dt)
                self.assertTrue(dec["send"], dec)
                self.assertEqual(dec["slot_id"], expected_slot)

    def test_scheduled_notification_gating_rules_and_manual_override(self):
        bundle = data_mod.verify_snapshot_bundle(self.root, self.fresh_now)
        scheduled_now = self.fresh_now  # Deterministically 10:05 AM NST, independent of live data
        state = {"schema_version": 1, "last_delivered": None, "history": []}

        decision = data_mod.evaluate_notification(bundle, state, "scheduled", scheduled_now)
        self.assertTrue(decision["send"])
        self.assertEqual(decision["slot_id"], "2026-12-01T10:00-NST")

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
        # Note: BRP peaked & updated before t_prev (collected_at - 4h), and minor_state was delivered at collected_at - 1h.
        minor_state = {
            "schema_version": 1,
            "last_delivered": {
                "scheduled_slot_id": "2026-11-30T22:00-NST",
                "collected_at": utc_stamp(self.collected_at - timedelta(hours=1)),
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
        stale_now = self.collected_at + timedelta(hours=5)
        stale_bundle = data_mod.verify_snapshot_bundle(self.root, stale_now)
        self.assertFalse(data_mod.evaluate_notification(stale_bundle, state, "scheduled", stale_now)["send"])
        res, report_md, _ = reporter.run_pipeline(self.root, mode="manual", dry_run=True, commit_sha="a" * 40, now_utc=stale_now, workflow_runs=[])
        self.assertTrue(res["decision"]["send"])
        self.assertIn("STALE DATA WARNING", report_md)

    def test_13_section_markdown_contains_all_required_sections_and_commit_urls(self):
        sha = "1234567890abcdef1234567890abcdef12345678"
        res, compact, payload = reporter.run_pipeline(
            self.root,
            mode="full_report",
            dry_run=True,
            commit_sha=sha,
            now_utc=self.fresh_now,
            workflow_runs=[],
        )
        self.assertTrue(res["valid"])
        self.assertEqual(compact.count("\n## "), 5)
        md = reporter.build_13_section_markdown(
            data_mod.verify_snapshot_bundle(self.root, self.fresh_now),
            res["pipeline_status"], res["decision"], sha, self.fresh_now,
        )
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
