import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import collect_servers as collector
from scripts import server_sources as sources
from scripts.render_servers import freshness

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 29, 18, 10, tzinfo=timezone.utc)
STAMP = collector.utc_stamp(NOW)
ORIGINAL = "3818579618"
OTHER_ORIGINAL = "3842450523"
PACK = "3760914787"
ITEMS = {ORIGINAL: "BRP", OTHER_ORIGINAL: "408"}
PACKS = {PACK: {"original_ids": [ORIGINAL, OTHER_ORIGINAL]}}


def observation(mods, *, at=STAMP, provider=sources.BEANS, online=True, complete=True, port=2302):
    return {
        "source": provider, "source_id": "same-ip", "source_url": "https://dayzbeanslauncher.com/metrics",
        "name": "DayZ", "ip": "46.4.107.80", "game_port": port, "retrieved_at": at,
        "online": online, "inventory_complete": complete, "country": "Germany", "map": "Nasdara",
        "players": 10, "max_players": 20, "mods": [{"id": item, "title": name} for item, name in mods],
    }


class ServerAdoptionTests(unittest.TestCase):
    def test_exact_ids_deduplication_and_overlapping_matches(self):
        a = observation([(ORIGINAL, "BRP"), (ORIGINAL + "9", "Coincidence"), ("123456789", "Custom asset pack")])
        b = observation([(PACK, "Weapon pack")], provider=sources.DAYZ_METRICS, complete=False)
        c = observation([(PACK, "Weapon pack")], port=2303)
        registry, changes = collector.update_registry({}, [a, b, c], ITEMS.keys() | PACKS.keys())
        report = collector.report_numbers(registry, ITEMS, PACKS, True)
        totals = report["metrics"]
        self.assertEqual((totals["direct"], totals["indirect"], totals["either"], totals["both"]), (1, 2, 2, 1))
        self.assertEqual((totals["population"], totals["capacity"]), (20, 40))
        self.assertEqual(report["mods"][0], {"id": ORIGINAL, "name": "BRP", "direct": 1, "indirect": 2, "either": 2})
        self.assertEqual(report["repack_candidates"][0]["id"], "123456789")
        self.assertEqual(len(changes["new_servers"]), 2)

    def test_offline_and_incomplete_inventories_cannot_remove_installation(self):
        tracked = ITEMS.keys() | PACKS.keys()
        saved, _ = collector.update_registry({}, [observation([(ORIGINAL, "BRP")])], tracked)
        key = next(iter(saved))
        next_time = collector.utc_stamp(NOW + timedelta(hours=2))
        for online, complete in ((False, True), (True, False), (None, True)):
            current, changes = collector.update_registry(saved, [
                observation([], at=next_time, online=online, complete=complete)
            ], tracked)
            self.assertEqual(current[key]["installed_ids"], [ORIGINAL])
            self.assertEqual(changes["removed_installations"], [])
        current, changes = collector.update_registry(saved, [], tracked)
        self.assertEqual(current[key]["installed_ids"], [ORIGINAL])
        self.assertEqual(changes["removed_installations"], [])
        self.assertEqual(collector.report_numbers(current, ITEMS, PACKS, False)["metrics"]["last_known_only"], 1)
        current, changes = collector.update_registry(saved, [observation([], at=next_time)], tracked)
        self.assertEqual(current[key]["installed_ids"], [])
        self.assertEqual(changes["removed_installations"], [{"server": key, "workshop_id": ORIGINAL}])
        returning, changes = collector.update_registry(current, [
            observation([(ORIGINAL, "BRP")], at=collector.utc_stamp(NOW + timedelta(hours=3)))
        ], tracked)
        self.assertEqual(changes["returning_servers"], [key])

    def test_public_feed_parses_exact_ids_and_keeps_unknown_fields(self):
        item = {"endpoint": {"ip": "46.4.107.80", "port": 2492}, "gamePort": 2491,
                "name": "DayZ", "map": "Nasdara", "players": 0, "maxPlayers": 20, "password": True,
                "mods": [{"steamWorkshopId": int(PACK), "name": "Pack"}]}
        rows, cover = sources.parse_dzsa({"result": [item]}, STAMP, {PACK}, set())
        self.assertEqual(rows[0]["mods"][0]["id"], PACK)
        self.assertIsNone(rows[0]["online"])
        self.assertTrue(rows[0]["password"])
        self.assertEqual(cover["inventories_scanned"], 1)
        item["mods"] = [{"steamWorkshopId": PACK + "1", "name": "Pack"}]
        rows, cover = sources.parse_dzsa({"result": [item]}, STAMP, {PACK}, set())
        self.assertFalse(rows)
        with self.assertRaises(ValueError):
            sources.parse_dzsa({"result": []}, STAMP, {PACK}, set())

    def test_unavailable_source_preserves_latest_and_throttles_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / "data", root / "data", ignore=shutil.ignore_patterns(
                "registry.json", "attempt.json", "repack_history.jsonl"
            ))
            work = root / "data" / "servers"
            for name in ("latest.json", "history.jsonl"):
                (work / name).unlink(missing_ok=True)
            initial = collector.collect(root, NOW, "manual-evidence", network=False)
            self.assertEqual(initial["metrics"]["indirect"], 1)
            self.assertEqual(freshness(initial, NOW), "partial")
            self.assertEqual(freshness(initial, NOW + timedelta(hours=5)), "stale")
            files = {name: (work / name).read_bytes() for name in ("latest.json", "registry.json", "history.jsonl")}
            with patch.object(collector.dayzmetrics, "discover", side_effect=OSError("unreachable")), \
                    patch.object(collector, "fetch_dzsa", side_effect=OSError("unreachable")) as fetch:
                collector.collect(root, NOW + timedelta(hours=5), "failed")
                collector.collect(root, NOW + timedelta(hours=5, minutes=12), "retry")
            fetch.assert_called_once()
            self.assertEqual({name: (work / name).read_bytes() for name in files}, files)
            rendered = json.loads((root / "reports" / "servers_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(rendered["status_at_render"], "stale")
            self.assertEqual(rendered["latest_attempt_sources"][sources.DZSA]["status"], "unavailable")
            self.assertEqual(rendered["metrics"]["indirect"], 1)
