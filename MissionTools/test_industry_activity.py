import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bot_activity
import industry_activity as industry
from eden_events import summarize


class TestIndustryActivity(unittest.TestCase):
    def setUp(self):
        self.world = sqlite3.connect(":memory:")
        self.addCleanup(self.world.close)
        self.catalog = sqlite3.connect(":memory:")
        self.addCleanup(self.catalog.close)
        self.catalog.executescript("""
            CREATE TABLE ItemGroup(Id,CategoryId);
            INSERT INTO ItemGroup VALUES(1,9),(2,25),(3,4);
            CREATE TABLE ItemType(Id,Name,GroupId);
            INSERT INTO ItemType VALUES(1130,'Blueprint',1),(1230,'Veldspar',2),(34,'Tritanium',3),
              (215,'Iron <S>',4);
        """)
        self.world.executescript("""
            CREATE TABLE WorldCapsuleerAgent(PilotId);
            INSERT INTO WorldCapsuleerAgent VALUES(1),(2),(3);
            CREATE TABLE WorldCapsuleerSuspension(PilotId);
            INSERT INTO WorldCapsuleerSuspension VALUES(3);
            CREATE TABLE WorldCapsuleerCommunity(PilotId,Progress);
            INSERT INTO WorldCapsuleerCommunity VALUES(1,'{"Activity":4,"FactorySupply":{}}'),(3,'{"Activity":4}');
            CREATE TABLE WorldCapsuleerHauler(PilotId,Progress);
            INSERT INTO WorldCapsuleerHauler VALUES(2,'{"CorporationSupply":{"FactorySupply":{}}}');
            CREATE TABLE WorldItem(OwnerId,TypeId);
            INSERT INTO WorldItem VALUES(1,1130),(3,1130),(1,34),(4,1130);
            CREATE TABLE WorldIndustryJob(Id,PilotId,OutputCorporationId,Activity,Status,ProductTypeId,
                OutputQuantity,MaterialsJson,SuspendedAt,CapsuleerSuspendedTicks);
            INSERT INTO WorldIndustryJob VALUES
                (1,1,7,1,101,215,100,'{"34":4}',NULL,NULL),
                (2,1,7,1,1,215,200,'{"34":8}',NULL,NULL),
                (3,3,7,1,1,215,300,'{"34":12}',NULL,NULL);
            CREATE TABLE WorldPersonalMiningLog(PilotId,TypeId,Quantity);
            INSERT INTO WorldPersonalMiningLog VALUES(1,1230,200);
            CREATE TABLE WorldMarketTrade(Id,PilotId,OrderId,TypeId,IsBuy,Quantity,PriceCents,StationId,CounterpartyId);
            INSERT INTO WorldMarketTrade VALUES(10,1,42,1230,0,500,40,101,77);
            CREATE TABLE WorldMarketOrder(Id,TypeId,OwnerId,StationId,Bid);
            INSERT INTO WorldMarketOrder VALUES(42,1230,77,101,1);
        """)
        self.start = industry.baseline(self.world)

    def test_requests_distinguish_operators_from_sites(self):
        progress = json.dumps(dict(FactorySupply=dict(StationId=30, CorporationId=5,
            Materials=[dict(TypeId=34, RequiredQuantity=8), dict(TypeId=34, RequiredQuantity=4),
                       dict(TypeId=35, RequiredQuantity=0)])))
        self.world.execute("UPDATE WorldCapsuleerCommunity SET Progress=?", (progress,))
        self.world.execute("UPDATE WorldCapsuleerHauler SET Progress=?", (progress,))
        self.assertEqual(industry._requests(self.world), ({"34": 2}, 1, 1))

    def test_seed_and_light_capture(self):
        row = industry.capture(self.world, None, self.start, final=False)
        self.assertNotIn("demand", row)
        self.assertNotIn("mined_units", row["totals"])
        self.assertEqual(row["totals"], dict(started=0, delivered=0, installed=1, paused=1, firms=1,
            operators=1, operators_mining=1, mining_now=1, output_units=0, delivered_by=0,
            output_types=0, factory_requests=1, factory_couriers=1, planetary=0))

    def test_ongoing_and_new_jobs_market_and_reports(self):
        self.world.executescript("""
            UPDATE WorldIndustryJob SET Status=101 WHERE Id=2;
            INSERT INTO WorldIndustryJob VALUES
                (4,1,7,1,101,215,400,'{"34":16}',NULL,NULL),
                (5,2,7,5,101,1130,10,'{}',NULL,NULL),
                (6,1,7,1,1,215,500,'{"34":20}',NULL,NULL),
                (7,1,7,1,1,215,100,'{"34":4}',NULL,NULL),
                (8,4,8,1,101,215,700,'{"34":28}',NULL,NULL);
            UPDATE WorldPersonalMiningLog SET Quantity=250;
            INSERT INTO WorldPersonalMiningLog VALUES(2,1230,50),(4,1230,800);
            INSERT INTO WorldMarketTrade VALUES
                (11,1,42,1230,0,20,40,101,77),(12,1,42,1230,0,30,40,101,66),
                (13,1,42,1230,1,60,40,101,77),(14,1,42,34,0,200,40,101,77),
                (15,4,42,1230,0,40,40,101,77);
        """)
        with patch.object(industry.industry_demand, "diagnose", return_value={"funded": 0}):
            row = industry.capture(self.world, self.catalog, self.start)
            full = industry.capture(self.world, self.catalog)
        self.assertEqual(row["scope"], "run")
        self.assertEqual(full["scope"], "history")
        self.assertEqual(full["totals"]["output_units"], 700)
        self.assertEqual(row["totals"]["output_units"], 600)
        self.assertEqual(row["totals"]["operators"], 1)
        self.assertEqual(row["totals"]["delivered"], 3)
        self.assertEqual(row["totals"]["delivered_by"], 2)
        self.assertEqual(row["products"], {"215": dict(started=3, planned_units=1000, delivered=2, installed=2, units=600)})
        self.assertEqual(row["materials"], {"34": 40})
        self.assertEqual(row["mining"], {"1230": 100})
        self.assertEqual(row["sales"]["1230"]["npc_units"], 20)
        self.assertEqual(row["totals"]["ore_other_cents"], 1200)
        self.assertEqual(row["blueprints"], {"1130": 1})
        self.assertEqual(row["totals"]["blueprint_owners"], 1)
        with TemporaryDirectory() as out:
            folder = Path(out)
            (folder / "agent.json").write_text("{}", encoding="utf-8")
            bots = dict(industry=row, checkpoint="2026-01-01T00:00:00+00:00")
            (folder / "bots.json").write_text(json.dumps(bots), encoding="utf-8")
            bot_activity.render(folder, {"main": bots}, finished=True)
            page = (folder / "bots.html").read_text(encoding="utf-8")
            self.assertIn("Iron &lt;S&gt;", page)
            self.assertIn("<td>600</td><td>—</td>", page)
            (folder / "events.jsonl").touch()
            detail = summarize(folder, final=True)
            self.assertEqual(detail["industry"], row)
            self.assertEqual(json.loads((folder / "telemetry.json").read_text(encoding="utf-8")), detail)
            self.assertIn("fleet", detail)


if __name__ == "__main__":
    unittest.main()
