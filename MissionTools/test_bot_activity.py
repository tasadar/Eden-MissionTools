import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from bot_activity import baseline, combat, readonly, SEED, workload
from eden_events import summarize


class BotActivityTests(unittest.TestCase):
    def test_trace_replay_and_fight_boundaries(self):
        events = []
        def emit(kind, **data):
            events.append(json.dumps(dict(utc="test",kind=kind,data=data,dropped=0))+"\n")

        def hit(t, a, b, ship=11, system=1):
            ids = {1:ship, 2:22, 3:33}
            emit("hit", now=t*10**7, source=a, victim=b, sourceShip=ids[a], ship=ids[b], system=system, damage=7)
        emit("launch", now=0, pilot=1, ship=11, activity="Pve", hull=603,system=1)
        hit(1,1,2)
        hit(61,2,1)
        hit(122,1,2)
        hit(123,1,2,ship=12)
        hit(124,1,2,ship=12,system=2)
        hit(125,3,2)
        emit("launch", now=130*10**7, pilot=1, ship=12, activity="Roam",hull=603,system=2)
        emit("dock", now=160*10**7, pilot=1, ship=12)
        emit("review",pilot=1,result="Purchased")
        emit("issued",pilot=1,ship=11,hull=603)
        emit("issued",pilot=1,ship=12,hull=603)
        emit("pvp_sortie",pilot=1,ship=11)
        emit("pvp_sortie",pilot=1,ship=12)
        emit("shortage",pilot=2,station=40,item=10,requested=8,quoted=3)
        emit("checkpoint",generation=1,tables=[dict(table="Ship",rows=8,commands=2,allocated=100,ms=1.5)])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            file = path / "events.jsonl"
            file.write_bytes(("".join(events)+'{"kind":').encode())
            s = summarize(path, final=True, pilots=[1,2],losses=[(11,1,2,None,603,1,122*10**7,"pvp")])
            self.assertEqual((s["fights"],s["hits"],s["buyers"]), (4,5,1))
            self.assertEqual(s["shortages"][0]["item"],10)
            self.assertEqual(s["unfinished_bytes"],8)
            self.assertEqual(s["fleet"],dict(issued=2,recipients=1,pvp_sorties=2,pvp_pilots=1,engaged=2))
            self.assertFalse(s["healthy"])
            with file.open("ab") as out:
                out.write(b'"review","data":{"pilot":2,"result":"Training"},"utc":"test","dropped":0}\n')
            s = summarize(path,final=True)
            self.assertTrue(s["healthy"])
            self.assertEqual((s["totals"]["lost"],s["totals"]["pvp"]), (1,1))
            self.assertEqual(s["exposure"][0]["losses_per_100h"], round(360000/122,3))
            self.assertEqual(s["reviews"],{"Purchased":1,"Training":1})
            self.assertEqual(s["projection"][0]["rows"],8)
            with closing(sqlite3.connect(path/"bots.sqlite")) as db:
                self.assertEqual(db.execute("SELECT seconds,damage_a_to_b,damage_b_to_a FROM fights WHERE episode=1").fetchone(),
                                 (60,7,7))
                self.assertEqual(db.execute("SELECT outcome,seconds FROM sorties ORDER BY start_tick").fetchall(),
                                 [("pvp",122),("docked",30)])

    @unittest.skipUnless(SEED.is_file(), "Requires a local 5000-pilot seed")
    def test_seed_does_not_count_as_new_damage_or_losses(self):
        with closing(readonly(SEED)) as db:
            losses, pairs = combat(db, baseline())
            self.assertEqual(losses.total(), 0)
            self.assertFalse(pairs)
            work = workload(db)
            self.assertEqual(work["with_job"], 5000)
            self.assertEqual(sum(work["assignments"].values()), 5000)

    def test_damage_pairs_and_final_blows(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE WorldCapsuleerAgent(PilotId);
        INSERT INTO WorldCapsuleerAgent VALUES(1),(2),(3);
        CREATE TABLE WorldShip(Id,OwnerId);
        INSERT INTO WorldShip VALUES(11,1),(22,2),(33,3);
        CREATE TABLE WorldCombatDamage(VictimId,AttackerId,PartyJson,Damage);
        INSERT INTO WorldCombatDamage VALUES(11,22,'{"CharacterId":2}',40),
          (22,11,'{"CharacterId":1}',10),(33,22,'{"CharacterId":2}',8);
        CREATE TABLE WorldShipLoss(ShipId,PilotId,AttackerPilotId,NpcId);
        INSERT INTO WorldShipLoss VALUES(30,3,1,NULL),(31,3,NULL,91),(40,3,2,NULL);
        CREATE TABLE WorldCombatReport(Id,PilotId,IsLoss,Data);
        """)
        db.execute("INSERT INTO WorldCombatReport VALUES(10,3,1,?)", (json.dumps({
            "Victim": {"EntityId": 30}, "FinalBlow": {"CharacterId": 1, "EntityId": 11, "Damage": 100},
            "OtherAttackers": [{"CharacterId": 2, "EntityId": 22, "Damage": 5}]}),))
        losses, pairs = combat(db, ({(33,22):(3,2,8), (30,22):(3,2,5)}, {40}, 9))
        self.assertEqual(losses, {"npc": 1, "pvp": 1})
        self.assertEqual(pairs, {(1,2), (1,3)})
        db.execute("UPDATE WorldCombatDamage SET Damage=9 WHERE VictimId=33")
        self.assertEqual(combat(db, ({(33,22):(3,2,8)}, {40}, 10))[1], {(1,2), (1,3), (2,3)})
