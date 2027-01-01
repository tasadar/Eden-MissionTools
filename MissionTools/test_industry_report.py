import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
from unittest.mock import patch

import industry_report as report


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "срез #1.sqlite"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE WorldCapsuleerProvisioning(WorldSeed);
                INSERT INTO WorldCapsuleerProvisioning VALUES(10);
                CREATE TABLE WorldCapsuleerClock(ElapsedTicks);
                INSERT INTO WorldCapsuleerClock VALUES(111);
                CREATE TABLE WorldConfigurationState(ActiveRevisionId);
                INSERT INTO WorldConfigurationState VALUES(2);
                CREATE TABLE WorldConfigurationRevision(Id,Document);
                INSERT INTO WorldConfigurationRevision VALUES
                  (2,'{"settings":{"economy":{"standardMarket":true},"capsuleers":{}}}');
                CREATE TABLE WorldCapsuleerAgent(PilotId,Career);
                INSERT INTO WorldCapsuleerAgent VALUES(1,1),(2,2),(3,1);
                CREATE TABLE WorldCapsuleerSuspension(PilotId);
                INSERT INTO WorldCapsuleerSuspension VALUES(3);
            """)

    def test_read_only(self):
        with report.snapshot(self.path) as db, self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM WorldCapsuleerAgent")

    def test_invalid_baseline(self):
        with patch.object(report.industry_activity, "baseline", return_value={}):
            for seed, ticks in [((11,), 100), ((10,), 112)]:
                with self.subTest(seed=seed, ticks=ticks), patch.object(
                    report, "_identity", side_effect=[(seed, ticks), ((10,), 111)]
                ), self.assertRaises(ValueError):
                    report.collect(self.path, self.path, self.path)

    def test_population_and_cash(self):
        sample = dict(scope="history", final=True, products={}, materials={},
                      demand=dict(funded=0, local_candidate=0),
                      totals=dict(operators=1, operators_mining=1, ore_npc_cents=121034, ore_other_cents=0))
        with patch.object(report.industry_activity, "capture", return_value=sample):
            result = report.collect(self.path, self.path)
        self.assertEqual(result["context"]["enabled"], 2)
        self.assertEqual(result["context"]["miners"], 1)
        page = report.render(result)
        self.assertRegex(page, r"Standard · \d\d\.\d\d\.\d{4} \d\d:\d\d")
        self.assertIn("1&#8239;210,34", page)
        self.assertIn("Накопленная история", page)


if __name__ == "__main__":
    unittest.main()
