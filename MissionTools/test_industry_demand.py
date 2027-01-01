import json
import sqlite3
import unittest

from industry_demand import diagnose, render_demand


class DemandTests(unittest.TestCase):
    def setUp(self):
        self.world = sqlite3.connect(":memory:")
        self.catalog = sqlite3.connect(":memory:")
        self.addCleanup(self.world.close)
        self.addCleanup(self.catalog.close)
        self.catalog.executescript("""
            CREATE TABLE ItemType(Id INTEGER PRIMARY KEY,Name TEXT);
            INSERT INTO ItemType VALUES(1,'Part <A>'),(2,'Hull');
            CREATE TABLE Station(Id INTEGER PRIMARY KEY,OperationId INTEGER);
            INSERT INTO Station VALUES(10,4),(20,5);
            CREATE TABLE SourceRecord(Dataset TEXT,Key TEXT,Data TEXT);
            INSERT INTO SourceRecord VALUES
            ('client/stationoperations','4','{"services":[7,14]}'),
            ('client/stationoperations','5','{"services":[7]}');
        """)
        for bp, product in [(100, 1), (101, 1), (102, 2)]:
            recipe = dict(blueprintTypeID=bp, activities=dict(manufacturing=dict(
                products=[dict(typeID=product, quantity=1)], time=100, materials=[dict(typeID=8, quantity=5)])))
            self.catalog.execute("INSERT INTO SourceRecord VALUES('client/blueprints',?,?)", (str(bp), json.dumps(recipe)))
        self.world.executescript("""
            CREATE TABLE WorldCapsuleerAgent(PilotId INTEGER PRIMARY KEY);
            INSERT INTO WorldCapsuleerAgent VALUES(7);
            CREATE TABLE WorldPersonalOrder(TypeId,StationId,PriceCents,Remaining,EscrowCents,
                PilotId,Status,Bid,Expires,Issued DEFAULT 1,Modified,ClosedAt);
            CREATE TABLE WorldMarketTrade(Time);
            INSERT INTO WorldMarketTrade VALUES(10);
            CREATE TABLE WorldMarketOrder(TypeId,StationId,Bid,Remaining,PriceCents);
            CREATE TABLE WorldItem(TypeId,LocationId,BlueprintRuns);
        """)

    def order(self, product=1, station=10, cents=100, qty=2, escrow=200, pilot=7, status=0, bid=1, expires=20):
        self.world.execute("""INSERT INTO WorldPersonalOrder
            (TypeId,StationId,PriceCents,Remaining,EscrowCents,PilotId,Status,Bid,Expires)
            VALUES(?,?,?,?,?,?,?,?,?)""", (product, station, cents, qty, escrow, pilot, status, bid, expires))

    def test_only_live_bids_and_funded_volume(self):
        self.order(escrow=99)
        self.order(status=1)
        self.order(bid=0)
        self.order(expires=10)
        self.order(qty=0)
        self.order(cents=0)
        empty = diagnose(self.world, self.catalog)
        self.assertEqual((0, 0), (empty["funded"], empty["units"]))
        self.assertTrue(render_demand(empty))
        self.order(qty=9, escrow=250, pilot=15)
        self.order(product=99, station=999)
        d = diagnose(self.world, self.catalog)
        self.assertEqual([2, 1, 4, 400, 1, 1, 1, 1], [d[k] for k in (
            "funded", "bot_bids", "units", "gross_cents", "unknown_station", "factory", "no_recipe", "no_blueprint")])
        self.assertIn("Part &lt;A&gt;", render_demand(d))

    def test_distinct_bids_even_with_multiple_recipes_and_offers(self):
        self.order()
        self.order(station=20)
        self.world.executescript("""
            INSERT INTO WorldMarketOrder VALUES(100,30,0,1,200),(101,40,0,1,500),
                (100,10,1,1,1),(100,10,0,0,1);
        """)
        self.order(product=101, cents=50, bid=0, expires=9)
        d = diagnose(self.world, self.catalog)
        self.assertEqual((2, 2, 2, 0), (d["funded"], d["remote_only"], d["price_barrier"], d["local_candidate"]))
        self.order(product=101, cents=50, bid=0)
        d = diagnose(self.world, self.catalog)
        self.assertEqual((0, 1, 1), (d["price_barrier"], d["local_candidate"], d["remote_only"]))
        self.assertEqual(50, d["by_product"][0]["min_ask_cents"])

    def test_owned_copy_exhaustion_and_missing_service(self):
        self.order(product=2)
        self.order(product=2, station=20)
        self.world.execute("INSERT INTO WorldItem VALUES(102,10,0)")
        self.assertEqual(2, diagnose(self.world, self.catalog)["no_blueprint"])
        self.world.executescript("INSERT INTO WorldItem VALUES(102,10,3),(102,20,-1);")
        d = diagnose(self.world, self.catalog)
        self.assertEqual((1, 2, 0), (d["local_candidate"], d["local_blueprint"], d["price_barrier"]))
        self.assertTrue(d["by_product"][0]["owned_anywhere"])


if __name__ == "__main__":
    unittest.main()
