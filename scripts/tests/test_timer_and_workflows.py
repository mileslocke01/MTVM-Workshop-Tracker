import json
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from scripts import workshop_timer as timer

ROOT = Path(__file__).resolve().parents[2]


class FakeResponse:
    def __init__(self, status=204, body=b""):
        self.status = status
        self._buf = BytesIO(body)

    def read(self, *args):
        return self._buf.read(*args)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TimerAndWorkflowTests(unittest.TestCase):
    def test_scheduled_windows_cover_nst_and_ndt_10am_and_10pm(self):
        # Winter NST (UTC-3:30): 10:00 AM = 13:30 UTC, 10:00 PM = 01:30 UTC
        self.assertEqual(
            timer.scheduled_report_window(datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc)),
            "2026-12-01T10:00-NST",
        )
        self.assertEqual(
            timer.scheduled_report_window(datetime(2026, 12, 2, 1, 30, tzinfo=timezone.utc)),
            "2026-12-01T22:00-NST",
        )
        # Summer NDT (UTC-2:30): 10:00 AM = 12:30 UTC, 10:00 PM = 00:30 UTC
        self.assertEqual(
            timer.scheduled_report_window(datetime(2026, 7, 15, 12, 30, tzinfo=timezone.utc)),
            "2026-07-15T10:00-NDT",
        )
        self.assertEqual(
            timer.scheduled_report_window(datetime(2026, 7, 16, 0, 30, tzinfo=timezone.utc)),
            "2026-07-15T22:00-NDT",
        )
        # Intermediate collection tick (e.g., 16:45 UTC = 1:15 PM NST -> outside [-10m, +4h] after 10 AM? 3h15m IS catchup;
        # check 18:30 UTC = 3:00 PM NST -> 5h after 10 AM -> collect_only)
        self.assertIsNone(timer.scheduled_report_window(datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc)))
        self.assertEqual(timer.dispatch_mode(datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc)), "collect_only")

    def test_next_run_handles_early_wakeup_without_raising(self):
        now = datetime(2026, 11, 28, 6, 9, 11, tzinfo=timezone.utc)
        due = datetime(2026, 11, 28, 6, 45, 0, tzinfo=timezone.utc)
        self.assertEqual(timer.next_run(now, due), due)

    def test_dispatch_accepts_204_and_200_with_standard_api_version(self):
        captured = {}

        def fake_urlopen(req, timeout=15):
            captured["version"] = req.headers.get("X-github-api-version")
            return FakeResponse(status=204)

        with patch.object(timer, "urlopen", side_effect=fake_urlopen):
            timer.dispatch("tok", "workshop-tracker.yml", {"mode": "collect_only"})
        self.assertEqual(captured["version"], "2022-11-28")

        with patch.object(timer, "urlopen", return_value=FakeResponse(status=200, body=json.dumps({"workflow_run_id": 99}).encode())):
            timer.dispatch("tok", "workshop-tracker.yml", {"mode": "auto"})

    def test_inspect_tracker_state_avoids_overlaps_and_tracks_retry_increment(self):
        now = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
        queued = timer.inspect_tracker_state([{"status": "queued", "created_at": "2026-12-01T13:55:00Z"}], now)
        self.assertFalse(queued["dispatch"])

        recent_ok = timer.inspect_tracker_state([{"status": "completed", "conclusion": "success", "created_at": "2026-12-01T13:50:00Z"}], now)
        self.assertFalse(recent_ok["dispatch"])

        failed = timer.inspect_tracker_state([{"status": "completed", "conclusion": "failure", "created_at": "2026-12-01T13:00:00Z"}], now)
        self.assertTrue(failed["dispatch"])
        self.assertEqual(failed["retry_increment"], 1)

    def test_report_tick_reuses_fresh_snapshot_across_both_seasons(self):
        from scripts.collect_portfolio import three_hour_slot
        from scripts.workshop_report_data import FRESH_FOR, LOCAL, scheduled_delivery_slot
        self.assertEqual(FRESH_FOR, timedelta(hours=2))
        for hour in range(0, 24, 3):
            primary = datetime(2026, 1, 12, hour, 17, tzinfo=timezone.utc)
            self.assertEqual(three_hour_slot(primary), three_hour_slot(primary + timedelta(hours=1)))
        for month, zone, age in [(1, "NST", 73), (7, "NDT", 13)]:
            for hour in (10, 22):
                tick = datetime(2026, month, 12, hour, tzinfo=LOCAL).astimezone(timezone.utc)
                primary = tick.replace(hour=tick.hour // 3 * 3, minute=17)
                self.assertEqual(tick - primary, timedelta(minutes=age))
                self.assertLess(tick - primary, FRESH_FOR)
                self.assertEqual(scheduled_delivery_slot(tick)[0], f"2026-{month:02}-12T{hour}:00-{zone}")
        yml = (ROOT / ".github/workflows/workshop-tracker.yml").read_text(encoding="utf8")
        self.assertIn('cron: "0 10,22 * * *"\n      timezone: "America/St_Johns"', yml)
        self.assertIn("github.event.schedule == '0 10,22 * * *'", yml)
        self.assertIn("steps.config.outputs.report_tick != 'true'", yml)
        self.assertEqual(yml.count("steps.config.outputs.report_tick == 'true'"), 2)
        self.assertIn('echo "mode=auto"', yml)

    def test_workflow_ordering_and_secret_handling(self):
        yml = (ROOT / ".github" / "workflows" / "workshop-tracker.yml").read_text(encoding="utf-8")
        self.assertLess(yml.index("collect_servers"), yml.index("--notify-only"))
        self.assertNotIn("vars.DISCORD_WEBHOOK_URL", yml)
        self.assertIn("secrets.DISCORD_WEBHOOK_URL", yml)
        self.assertIn("cancel-in-progress: false", yml)
        self.assertIn("17 */3 * * *", yml)
        self.assertIn("17 1,4,7,10,13,16,19,22 * * *", yml)
        self.assertIn("if: success() && steps.config.outputs.mode != 'collect_only'", yml)


if __name__ == "__main__":
    unittest.main()
