import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from scripts import collect_workshop as tracker

BRP = "3818579618"
NEW = "3849990001"
OTHER = "3849990002"
NOW = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)


def recorded_item(item_id=BRP, subscribers=20, peak=55):
    return {
        "id": item_id,
        "title": "Original title",
        "subscribers": subscribers,
        "subscriber_peak": peak,
        "visitors": 60,
        "favorites": 2,
    }


def steam_item(item_id=BRP, subscribers=26, creator=tracker.CREATOR):
    return {
        "publishedfileid": item_id,
        "result": 1,
        "creator": creator,
        "consumer_app_id": tracker.APP_ID,
        "title": "Current Steam title",
        "subscriptions": subscribers,
        "views": 70,
        "favorited": 3,
    }


class DiscoveryTests(unittest.TestCase):
    def test_pages_cover_the_whole_creator_listing(self):
        def page_response(url):
            self.assertEqual(urlsplit(url).path, f"/profiles/{tracker.CREATOR}/myworkshopfiles/")
            query = parse_qs(urlsplit(url).query)
            self.assertEqual(query["appid"], [str(tracker.APP_ID)])
            number = int(query["p"][0])
            ids = (BRP, NEW) if number == 1 else (OTHER,)
            cards = "".join(
                f'<div><a class="ugc" data-appid="{tracker.APP_ID}" '
                f'data-publishedfileid="{item_id}"></a></div>' for item_id in ids
            )
            return (
                '<div class="workshopBrowsePagingInfo">'
                f'Showing {2 * number - 1}-{number + 1} of 3 entries</div>'
                f'<div class="workshopBrowseItems">{cards}</div>'
                '<a class="ugc" data-appid="10" data-publishedfileid="123"></a>'
            ).encode()

        with patch.object(tracker, "read_steam", side_effect=page_response) as request:
            self.assertEqual(tracker.discover_ids(page_size=2), {BRP, NEW, OTHER})
        self.assertEqual(request.call_count, 2)

    def test_wrong_or_incomplete_steam_batch_fails(self):
        for detail in ([steam_item()], [steam_item(), steam_item()]):
            raw = json.dumps({"response": {"publishedfiledetails": detail}}).encode()
            with (
                self.subTest(detail=detail),
                patch.object(tracker, "read_steam", return_value=raw),
                self.assertRaisesRegex(ValueError, "unexpected Workshop IDs"),
            ):
                tracker.fetch_details([BRP, NEW])

    def test_utc_schedule_matches_newfoundland_minute_in_both_seasons(self):
        local = ZoneInfo(tracker.TIMEZONE)
        for month in (1, 7):
            run = datetime(2026, month, 1, 12, 45, tzinfo=timezone.utc)
            self.assertEqual(run.astimezone(local).minute, 15)
            self.assertEqual(tracker.hourly_slot(run + timedelta(minutes=12)), run)
        before = datetime(2026, 11, 28, 2, 44, tzinfo=timezone.utc)
        self.assertEqual(tracker.hourly_slot(before).hour, 1)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        names = patch.object(tracker, "VERIFIED_NAMES", {BRP: "BRP"})
        names.start()
        self.addCleanup(names.stop)

    def frame(self, hours_ago, rows, source="Steam Workshop API"):
        return {
            "collected_at": tracker.utc_stamp(NOW - timedelta(hours=hours_ago)),
            "source": source,
            "items": rows,
            "totals": tracker.sums(rows),
        }

    def prepare(self, frames):
        (self.data / "baseline.json").write_text(json.dumps(frames[0]), encoding="utf-8")
        (self.data / "latest.json").write_text(json.dumps(frames[-1]), encoding="utf-8")
        (self.data / "history.jsonl").write_text(
            "".join(json.dumps(frame) + "\n" for frame in frames), encoding="utf-8"
        )
        return {path.name: path.read_bytes() for path in self.data.iterdir()}

    def test_live_snapshot_keeps_history_peaks_and_attributes_discovered_items(self):
        prior = self.prepare([
            self.frame(720, [recorded_item(subscribers=10)], "Verified pre-update screenshots"),
            self.frame(168, [recorded_item(subscribers=15)]),
            self.frame(24, [recorded_item(subscribers=18)]),
            self.frame(2, [recorded_item(subscribers=20, peak=23)]),
        ])
        handled = {BRP: steam_item(), NEW: steam_item(NEW, 10), OTHER: steam_item(OTHER, 55, "123")}
        with (
            patch.object(tracker, "discover_ids", return_value={BRP, NEW, OTHER}),
            patch.object(tracker, "fetch_details", return_value=handled),
        ):
            latest = tracker.collect(self.data, NOW, "100", "workflow_dispatch")

        self.assertEqual((self.data / "baseline.json").read_bytes(), prior["baseline.json"])
        history = (self.data / "history.jsonl").read_bytes()
        self.assertTrue(history.startswith(prior["history.jsonl"]))
        self.assertEqual(len(history.splitlines()), 5)
        self.assertEqual(latest["new_items"], [NEW])
        self.assertEqual(latest["discovery"]["excluded_candidate_ids"], [OTHER])
        self.assertEqual(latest["renamed_items"][0]["id"], BRP)
        new_row = next(row for row in latest["items"] if row["id"] == NEW)
        self.assertIsNone(new_row["delta_subscribers"])
        self.assertIsNone(new_row["changes"]["30d"])
        lead = next(row for row in latest["items"] if row["id"] == BRP)
        self.assertEqual(lead["subscriber_peak"], 55)
        self.assertEqual(lead["changes"]["7d"]["subscribers"], 11)
        self.assertEqual(lead["changes"]["30d"]["subscribers"], 16)
        change = latest["portfolio_changes"]["24h"]
        self.assertEqual(change["comparable_delta"]["subscribers"], 8)
        self.assertEqual(change["new_item_initial_counts"]["subscribers"], 10)
        self.assertEqual(change["total_delta"]["subscribers"], 18)
        self.assertEqual(latest["milestones"]["portfolio"]["300"]["remaining"], 264)

        with (
            patch.object(tracker, "fetch_details") as fetch,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertIsNone(tracker.collect(self.data, NOW + timedelta(minutes=20), "101"))
            self.assertIsNone(tracker.collect(self.data, NOW + timedelta(hours=2), "100"))
        fetch.assert_not_called()
        self.assertEqual((self.data / "history.jsonl").read_bytes(), history)

    def test_fallback_keeps_known_mods_and_tracks_growth_since_first_seen(self):
        new_row = recorded_item(NEW, 5, 5)
        self.prepare([
            self.frame(30, [recorded_item()]),
            self.frame(24, [recorded_item()]),
            self.frame(10, [recorded_item(), new_row]),
            self.frame(4, [recorded_item()]),
        ])
        with (
            patch.object(tracker, "discover_ids", side_effect=OSError("timed out")),
            patch.object(tracker, "fetch_details", return_value={
                BRP: steam_item(), NEW: steam_item(NEW, 8),
            }) as fetch,
        ):
            latest = tracker.collect(self.data, NOW)
        fetch.assert_called_once_with(sorted([BRP, NEW]))
        self.assertEqual(latest["discovery"]["status"], "fallback")
        self.assertEqual(latest["new_items"], [])
        change = latest["portfolio_changes"]["24h"]
        self.assertEqual(change["new_item_initial_counts"]["subscribers"], 5)
        self.assertEqual(change["new_item_change_since_first_seen"]["subscribers"], 3)
        self.assertIsNone(latest["portfolio_changes"]["7d"])

    def test_invalid_statistics_leave_all_data_unchanged(self):
        original = self.prepare([self.frame(2, [recorded_item()])])
        for bad_detail in (
            {**steam_item(), "favorited": None},
            {**steam_item(), "views": 59},
            {**steam_item(), "consumer_app_id": 10},
            {**steam_item(), "creator": "123"},
            {**steam_item(), "visibility": 2},
        ):
            with (
                self.subTest(bad_detail=bad_detail),
                patch.object(tracker, "discover_ids", return_value={BRP}),
                patch.object(tracker, "fetch_details", return_value={BRP: bad_detail}),
                self.assertRaises(ValueError),
            ):
                tracker.collect(self.data, NOW)
            self.assertEqual(
                {path.name: path.read_bytes() for path in self.data.iterdir()}, original
            )
