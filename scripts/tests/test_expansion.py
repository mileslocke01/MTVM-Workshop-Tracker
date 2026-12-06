import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

from scripts import collect_comments as comments
from scripts import collect_rankings as rankings
from scripts import collect_servers as servers
from scripts import dayzmetrics, public_workshop as public, report_workshop, workshop_report_data as data
from scripts.tests.test_report_pipeline import BRP, COL_1, build_fixture_workspace

NOW = datetime(2026, 12, 3, 13, 37, tzinfo=timezone.utc)
STAMP = data.utc_stamp(NOW)


def comment(cid, text, parent=None):
    reply = f'data-parentcommentid="{parent}"' if parent else ""
    user = public.CREATOR if parent else "123"
    return (f'<div class="commentthread_comment" id="comment_{cid}" {reply}>'
            f'<a class="commentthread_author_link" href="{public.STEAM}/profiles/{user}">User</a>'
            '<span class="commentthread_comment_timestamp" data-timestamp="1795000000"></span>'
            f'<div class="commentthread_comment_text">{text}</div></div>')


class Pages:
    def __init__(self, *args):
        pass

    def get(self, url):
        query = parse_qs(urlsplit(url).query)
        if "myworkshopfiles" in url:
            body = f'<a href="/sharedfiles/filedetails/?id={COL_1}">MTVM Suite</a>'
        elif "browse/" in url:
            category = query["section"][0]
            label = "Collections" if category == "collections" else "Items"
            tag = query.get("requiredtags[]", [""])[0]
            item = COL_1 if category == "collections" else BRP
            sort = rankings.SORTS[query["browsesort"][0]]
            body = (f"Browsing: {label} {tag} {sort} 1 entries matching filters "
                    f'<a href="/sharedfiles/filedetails/?id={item}">result</a>')
        else:
            body = comment("1", "Compatible?")
        return body, STAMP, url


class Expansion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        build_fixture_workspace(self.root, NOW, run_id="101")
        self.data = self.root / "data"
        self.reports = self.root / "reports"

    def test_bad_combined_or_missing_history_blocks_publication(self):
        combined = self.reports / "combined.json"
        history = self.data / "repack_history.jsonl"
        original = public.read(combined)
        records = history.read_text(encoding="utf8")
        for case in ("missing", "empty", "wrong_run", "wrong_slot", "inflated"):
            with self.subTest(case=case):
                combined.write_text(json.dumps(original), encoding="utf8")
                history.write_text(records, encoding="utf8")
                if case == "missing":
                    combined.unlink()
                elif case == "empty":
                    history.write_text("", encoding="utf8")
                elif case == "inflated":
                    modified = public.read(combined)
                    modified["deduplicated_combined"]["totals"]["subscribers"] += 1000
                    combined.write_text(json.dumps(modified), encoding="utf8")
                else:
                    row = json.loads(records.splitlines()[-1])
                    row["collection_run_id" if case == "wrong_run" else "collection_slot"] = "bad"
                    history.write_text(json.dumps(row), encoding="utf8")
                self.assertFalse(data.verify_snapshot_bundle(self.root, NOW)["valid"])

    def test_missed_window_and_overlapping_updates(self):
        frames, _ = data.read_observations(self.data)
        self.assertIsNone(data.comparisons(frames, data.first_seen(frames))["7d"])
        nearest = data.nearest_comparisons(frames, data.first_seen(frames), {"7d": None, "12h": 1, "24h": 1, "30d": 1})
        self.assertEqual(nearest["7d"]["elapsed_seconds"], 4 * 86400)
        for lag in (25, 27):
            event = {"id": BRP, "type": "Steam update", "at": data.utc_stamp(NOW - timedelta(hours=lag)),
                     "previous_at": data.utc_stamp(frames[0].when)}
            data.apply_event_windows(event, frames)
            checkpoint = event["checkpoints"]["24h"]
            self.assertLess(checkpoint["before"]["offset_seconds"], 0)
            self.assertEqual(checkpoint["at_or_after"]["offset_seconds"], (lag - 24)*3600)
            self.assertEqual(event["windows"]["24h"] is None, lag == 27)
            frozen = json.dumps(event["windows"]["24h"])
            data.apply_event_windows(event, frames + [data.Observation(NOW + timedelta(minutes=3), frames[-1].items, frames[-1].totals)])
            self.assertEqual(json.dumps(event["windows"]["24h"]), frozen)

    def test_ranking_change_milestones_and_limited_absence(self):
        registry = {}
        coverage = {"category": "Weapon", "sort": "Most Popular (One Week)", "offset": 0,
                    "page": 1, "total": 120, "retrieved_at": STAMP}
        def observe(position):
            return rankings.observe(BRP, {"title": "BRP"}, coverage, position, registry)
        self.assertIn("First page", observe(24)["new_milestones"])
        self.assertIsNone(observe(None)["rank"])
        better = observe(8)
        self.assertEqual((better["previous_rank"], better["best"]), (24, 8))
        self.assertEqual(better["new_milestones"], ["Top 10"])
        self.assertEqual(observe(19)["best"], 8)
        self.assertRaises(ValueError, rankings.parse_page, "Login required", "trend", "Overall")

    def test_comment_import_edit_dedup_and_verified_reply(self):
        registry = {}
        def update(body):
            return comments.update_thread(registry, BRP, comments.Thread(body).rows, STAMP, "url")
        first = comment("1", "Is this compatible?")
        self.assertEqual(update(first), [])
        second = comment("2", "Please add &lt;script&gt; @everyone")
        changed = update(first + second + second)
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]["classification"], "suggestion")
        self.assertNotIn("<script>", public.safe(changed[0]["text"]))
        self.assertEqual(update(first + second), [])
        edited = update(comment("1", "Does it work with this?") + comment("3", "Yes", "1"))
        self.assertEqual(edited[0]["change"], "edited")
        self.assertFalse(edited[0]["possible_unanswered"])
        self.assertTrue(edited[1]["developer_reply"])
        self.assertIn("2", registry["threads"][BRP])
        self.assertRaises(ValueError, comments.Thread, "<html>temporarily unavailable</html>")

    def test_server_identity_incomplete_offline_and_provisional(self):
        url = "https://dayzmetrics.com/server/123/test"
        body = f'<h1>Test</h1> Status Offline Players online 0 / 20 Mods (2) <a href="/mod/{BRP}/brp">BRP</a>'
        row = dayzmetrics.detail(body + '<a href="/mod/0/other">Unknown</a>', STAMP, url)
        self.assertFalse(row["inventory_complete"])
        self.assertEqual(len(row["mods"]), 1)
        self.assertIsNone(row["ip"])
        registry, changes = servers.update_registry({}, [row, row], {BRP})
        self.assertEqual(len(changes["new_servers"]), 1)
        self.assertEqual(registry["DayZMetrics:123"]["adoption_state"], "offline")
        accepted, uncertain = servers.reconcile_sources(registry, [{**row, "source_id": "124"}])
        self.assertFalse(accepted)
        self.assertEqual(len(uncertain), 1)
        retained, changes = servers.update_registry(registry, [], {BRP})
        self.assertEqual(retained["DayZMetrics:123"]["adoption_state"], "historical")
        self.assertFalse(changes["removed_installations"])
        page = f'DayZ servers running BRP <a href="{public.STEAM}/sharedfiles/filedetails/?id={BRP}">Steam</a><a href="{url}">test</a>'
        self.assertEqual(dayzmetrics.listing(page, BRP), {"/server/123/test"})
        self.assertRaises(ValueError, dayzmetrics.listing, page, "12345")

    def test_public_server_pass_queries_every_listing_and_retains_screenshot(self):
        url = "https://dayzmetrics.com/server/123/test"
        registry = {"packs": [{"id": "456", "title": "Pack", "original_ids": [BRP]}]}
        (self.data / "repack_registry.json").write_text(json.dumps(registry), encoding="utf8")
        folder = self.data / "servers"
        evidence = {"public_inventory_observations": [], "publisher_associations": [],
                    "screenshot_observations": [{"name": "Unverified screenshot", "retrieved_at": STAMP}]}
        (folder / "evidence.json").write_text(json.dumps(evidence), encoding="utf8")
        visited = set()
        received = data.utc_stamp(NOW + timedelta(hours=3))

        class Metrics:
            retry_at = None

            def get(self, link):
                if "/mod/" in link:
                    key = link.split("/mod/")[1].split("/")[0]
                    visited.add(key)
                    return (f'DayZ servers running test <a href="{public.STEAM}/sharedfiles/filedetails/?id={key}">'
                            f'Steam</a><a href="{url}">test</a>'), received, link
                if link != url:
                    raise OSError("unavailable")
                body = f'<h1>Test</h1>Status Offline Mods (2)<a href="/mod/{BRP}/brp">BRP</a>'
                return body + '<a href="/mod/456/pack">Pack</a>', received, url

        with patch.object(dayzmetrics, "PublicPages", return_value=Metrics()), patch.object(
                servers, "fetch_dzsa", side_effect=OSError("timeout")):
            result = servers.collect(self.root, NOW + timedelta(hours=3), "next", fresh=True)
        self.assertEqual(visited, {r["id"] for r in public.read(self.data / "latest.json")["items"]} | {"456"})
        self.assertEqual(result["metrics"]["both"], 1)
        self.assertEqual(result["metrics"]["either"], 1)
        self.assertEqual(result["provisional"][0]["status"], "provisional")
        self.assertIsNone(result["servers"][0]["ip"])
        self.assertIn("Unverified screenshot", (self.reports / "servers.md").read_text(encoding="utf8"))
        self.assertEqual(public.read(self.reports / "servers_summary.json")["metrics"], result["metrics"])

    def test_workflow_runs_optional_jobs_after_primary_and_before_validation(self):
        workflow = (Path(__file__).parents[2] / ".github/workflows/workshop-tracker.yml").read_text(encoding="utf8")
        for name in ("rankings", "comments", "servers"):
            command = f"python3 -B -m scripts.collect_{name}"
            pos = workflow.index(command)
            self.assertLess(workflow.index("scripts.collect_portfolio"), pos)
            self.assertLess(pos, workflow.index("--render-only"))
            step = workflow[workflow.rindex("- name:", 0, pos):workflow.index("\n", pos)]
            self.assertIn("continue-on-error: true", step)
            self.assertIn("!= 'report_only'", step)
            self.assertIn("steps.config.outputs.fresh == 'true'", step)
        self.assertIn('echo "mode=auto"', workflow)
        self.assertIn('echo "fresh=false"', workflow)
        self.assertIn("workflow_dispatch:", workflow)

    def test_full_manual_and_scheduled_report_and_failure_retention(self):
        summary = self.root / "step.md"
        env = {"GITHUB_RUN_ID": "101", "GITHUB_RUN_NUMBER": "50", "GITHUB_STEP_SUMMARY": str(summary)}
        owned = {COL_1: {"title": "MTVM Suite", "creator": public.CREATOR, "result": 1, "consumer_app_id": 221100}}
        with (patch.dict(os.environ, env), patch.object(public, "now", return_value=NOW),
              patch.object(public, "fetch_details", return_value=owned),
              patch.object(public, "fetch_collection_details", return_value={COL_1: {"result": 1}})):
            for name, module in (("rankings", rankings), ("comments", comments)):
                folder = self.data / name
                public.collect(self.root, name, module.scan, module.render, client=Pages)
                snapshot = public.read(folder / "latest.json")
                self.assertEqual(snapshot, public.read(self.reports / f"{name}_summary.json"))
                self.assertEqual(snapshot["items"][COL_1]["title"], "MTVM Suite")
                if name == "rankings":
                    ranks = [r for r in snapshot["observations"] if r["id"] == COL_1]
                    self.assertEqual([r["rank"] for r in ranks], [1, 1])
                    self.assertEqual(len({r["sort"] for r in ranks}), 2)
                    ElementTree.parse(self.reports / "rankings.svg")
                self.assertIn("MTVM Suite", (self.reports / f"{name}.md").read_text(encoding="utf8"))
                before = {f: f.read_bytes() for f in folder.iterdir() if f.name != "attempt.json"}
                with patch.object(module, "scan", side_effect=OSError("unavailable")) as mock:
                    public.collect(self.root, name, module.scan, module.render, client=Pages)
                    mock.assert_not_called()
                    public.collect(self.root, name, module.scan, module.render, fresh=True, client=Pages)
                    mock.assert_called_once()
                self.assertEqual(before, {f: f.read_bytes() for f in before})
                self.assertEqual(public.read(folder / "attempt.json")["status"], "unavailable")
            for mode in ("full_report", "scheduled"):
                summary.unlink(missing_ok=True)
                result, text, _ = report_workshop.run_pipeline(self.root, mode=mode, now_utc=NOW, workflow_runs=[], render_only=True)
                self.assertTrue(result["valid"])
                for file in (self.root / "REPORT.md", self.reports / "latest.md", summary):
                    self.assertEqual(file.read_text(encoding="utf8"), text)
                self.assertEqual(text.count("\n## "), 5)
                self.assertEqual((self.reports / "detailed.md").read_text(encoding="utf8").count("\n## "), 13)
                self.assertIn("unavailable", text)
                self.assertIn("Run #50", text)
