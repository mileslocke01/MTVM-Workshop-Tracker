import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from render_workshop import chart_points
from workshop_report_data import build_report, read_observations, read_reported_history
from collect_workshop import utc_stamp

DATA = ROOT / "data"


class ReportedHistoryTests(unittest.TestCase):
    def test_earlier_observations_extend_charts_without_changing_tracker_windows(self):
        verified, latest = read_observations(DATA)
        frames, _, report = build_report(DATA)
        self.assertEqual(frames, verified)
        self.assertEqual(report["collected_at"], utc_stamp(verified[-1].when))
        self.assertEqual(report["collection_run_id"], latest.get("collection_run_id"))
        self.assertEqual(report["changes"]["all_time"]["reference_at"], utc_stamp(verified[0].when))

        history = report["reported_history"]
        reported = history["observations"]
        self.assertEqual([row["period"] for row in reported[:2]], ["morning", "evening"])
        self.assertTrue(all("time" not in row for row in reported[:2]))
        points = chart_points(frames, reported, "subscribers", None)
        self.assertEqual([value for _, value, early in points if early],
                         [128, 146, 180, 201, 225, 232])
        brp = chart_points(frames, reported, "subscribers", "3818579618")
        self.assertEqual([value for _, value, early in brp if early],
                         [52, None, None, None, None, None])
        comparison = history["comparison"]
        self.assertEqual(comparison["net"]["subscribers"], report["totals"]["subscribers"] - 128)
        if comparison["subscriber_growth"]:
            self.assertEqual(sum(comparison["subscriber_growth"].values()), comparison["net"]["subscribers"])

    def test_duplicate_and_overlapping_observations_are_rejected(self):
        frames, _ = read_observations(DATA)
        original = json.loads((DATA / "reported_history.json").read_text(encoding="utf-8"))
        first = original["observations"][0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reported_history.json"
            for rows in ([first, first], [{**first, "date": "2026-11-27"}]):
                with self.subTest(rows=rows):
                    path.write_text(json.dumps({**original, "observations": rows}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "older than tracker history"):
                        read_reported_history(path, frames[0].when)


if __name__ == "__main__":
    unittest.main()
