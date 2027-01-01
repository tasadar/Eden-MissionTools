import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import industry_decisions as trace


class DecisionsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "industry-events.jsonl"
        self.catalog = sqlite3.connect(":memory:")
        self.addCleanup(self.catalog.close)
        self.catalog.executescript("""
            CREATE TABLE ItemType(Id INTEGER PRIMARY KEY, Name);
            INSERT INTO ItemType VALUES(447, 'Test <scrambler>'),(1079,'Test blueprint');""")

    @staticmethod
    def event(stage, reason, decision=1, **fields):
        return dict(kind="industry", data=dict(now=134432067095287398, decision=decision, station=10,
                                               pilot=7, stage=stage, reason=reason, **fields))

    def capture(self, *events, footer=True, dropped=0):
        with self.path.open("w", encoding="utf-8") as file:
            print(json.dumps(dict(kind="industry_start")), file=file)
            for event in events:
                print(json.dumps(event), file=file)
            if footer:
                print(json.dumps(dict(kind="industry_end", data=dict(events=len(events), dropped=dropped))), file=file)
        return trace.summarize(self.path, self.catalog)

    def test_interleaving_and_multiple_attempts_in_one_decision(self):
        events = [
            self.event("batch", "Unprofitable", product=447, runs=3, net=1500, cost=3001),
            self.event("candidate", "NoBlueprintOffer", 2, product=447, blueprint=1079),
            self.event("batch", "Unprofitable", product=447, runs=2),
            self.event("decision", "NoFunding", 2, bids=0),
            self.event("decision", "Installed", product=447, bids=1)]
        result = self.capture(*events)
        self.assertTrue(result["summary"]["complete"])
        self.assertEqual(result["summary"]["decisions"], 2)
        self.assertEqual(result["summary"]["pilots"], 1)
        self.assertEqual(result["summary"]["checked_bids"], 2)
        self.assertEqual(result["summary"]["empty_bids"], 1)
        batch = result["groups"][0]
        self.assertEqual(batch["events"], 2)
        self.assertEqual(batch["outcomes"], {"Installed": 1})
        self.assertEqual(batch["example"]["outcome"], "Installed")
        self.assertEqual(batch["products"], {"447": 2})
        html = trace.render(json.loads(json.dumps(result)))
        self.assertIn("Test &lt;scrambler&gt;", html)
        self.assertIn("30.01 ISK", html)
        self.assertNotIn("<scrambler>", html)

    def test_complete_zero_does_not_mask_missing_or_partial(self):
        self.assertFalse(trace.summarize(self.path, self.catalog)["summary"]["complete"])
        self.assertTrue(self.capture()["summary"]["complete"])
        self.assertFalse(self.capture(footer=False)["summary"]["complete"])
        self.assertFalse(self.capture(dropped=1)["summary"]["complete"])
        incomplete = self.capture(self.event("candidate", "NoRecipe"))
        self.assertEqual(incomplete["summary"]["unfinished"], 1)
        self.assertFalse(incomplete["summary"]["complete"])
        self.assertEqual(incomplete["summary"]["decisions"], 0)
        self.assertIn("неполный", trace.render(incomplete))

    def test_duplicate_terminal_and_bad_json_are_reported(self):
        entry = self.event("decision", "NewReason")
        result = self.capture(entry, entry)
        self.assertFalse(result["summary"]["complete"])
        self.assertEqual(result["summary"]["decisions"], 1)
        self.assertIn("NewReason", trace.render(result))
        with self.path.open("ab") as log:
            log.write(b'{')
        self.assertEqual(trace.summarize(self.path, self.catalog)["summary"]["malformed"], 2)

    def test_early_stop_is_not_an_empty_market(self):
        result = self.capture(self.event("decision", "NoFactory"))
        self.assertEqual(result["summary"]["checked_bids"], 0)
        self.assertEqual(result["summary"]["empty_bids"], 0)
        self.assertTrue(result["summary"]["complete"])

    def test_missing_input_is_counted_by_item_without_duplicate_decisions(self):
        result = self.capture(self.event("batch", "MissingInput", item=447, available=0, required=2),
                              self.event("batch", "MissingInput", item=448, available=1, required=2),
                              self.event("decision", "SupplyPending", bids=2))
        batch = result["groups"][0]
        self.assertEqual(batch["items"], {"447": 1, "448": 1})
        self.assertEqual(batch["outcomes"], {"SupplyPending": 1})
        self.assertIn("Test &lt;scrambler&gt;", trace.render(result))


if __name__ == "__main__":
    unittest.main()
