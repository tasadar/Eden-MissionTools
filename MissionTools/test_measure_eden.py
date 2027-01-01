"""Offline tests. No Eden process, credentials, or live world are used."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import measure_eden as m
from eden_metrics import Recording, clean, log_event, performance


def snapshot(second, actions, failures=0):
    return dict(sampledAt=(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=second)).isoformat(),
                cpuPercent=10, activeSessions=0, checkpointFailed=False,
                resources=dict(workingSetBytes=200, privateMemoryBytes=350, managedMemoryBytes=80,
                               gen0Collections=1, gen1Collections=1, gen2Collections=0, processThreads=6,
                               threadPoolThreads=3, pendingWorkItems=0),
                lastCheckpoint=dict(generation=1, completedAt="2026-01-01T00:00:00Z", wait="00:00:00",
                                    capture="00:00:00.001", copy="00:00:00.020", projection="00:00:00",
                                    write="00:00:00.051", bytes=800),
                capsuleers=dict(materializedPilots=1, runtime=dict(
                    population=dict(agents=7387, enabledAgents=5000), jobs=5000, dueJobs=12,
                    oldestDelayTicks=10000, completedActions=actions, failures=failures, budgetOverruns=0,
                    blocked=[dict(reason="Trading", agents=2)], lastTurn="00:00:00.005")))


class RecordingTests(unittest.TestCase):
    def test_collector_crash_preserves_committed_rows(self):
        code = """
import os,sys
from eden_metrics import Recording
db = Recording(sys.argv[1])
for i in range(3):
    db.event(i, 'WARN', 'simulation warning')
    db.add(dict(sec=i, cpu_pct=i+10))
db.db.execute('UPDATE samples SET cpu_pct=-1')
os._exit(73)
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "main" / "metrics.sqlite"
            path.parent.mkdir()
            child = subprocess.run([sys.executable, "-B", "-c", code, path], cwd=Path(__file__).parent)
            self.assertEqual(child.returncode, 73)
            saved = m.recover(Path(temp))
            self.assertEqual(saved["runs"]["main"]["samples"], 3)
            self.assertEqual(saved["runs"]["main"]["event_counts"]["WARN"], 3)
            self.assertEqual(saved["runs"]["development"]["error"], "No database")
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("SELECT cpu_pct FROM samples ORDER BY id").fetchall(),
                                 [(10,), (11,), (12,)])
                self.assertEqual(db.execute("SELECT total FROM issues").fetchone()[0], 3)

    def test_server_process_exits_before_next_sample(self):
        # A stand-in exits abnormally after its first two API responses.
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "main"
            instance = Mock(meta={}, ip="127.0.0.3", admin_port=26203, env={})
            instance.name = "main"
            self.addCleanup(m.STOP.clear)
            code = "import sys,os; sys.stdin.readline(); print('[ERROR] test exit',file=sys.stderr,flush=True); os._exit(79)"
            with subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as proc, patch.object(m, "Admin") as factory:
                instance.start.return_value = proc
                def response(route):
                    if route == "performance":
                        return snapshot(0, 100)
                    if (path / "agent.json").is_file() and json.loads((path / "agent.json").read_text())["state"] == "ready":
                        proc.stdin.close()
                        proc.wait(timeout=5)
                    return dict(policy=dict(enabled=True, runWithoutPlayers=True, earnedPvpShips=True, activePilotCap=5000))
                factory.return_value.get.side_effect = response
                state = m.Run(path, 3, 1, instance).run()
                self.assertEqual(state, "failed")
                report = json.loads((path / "agent.json").read_text())
                self.assertEqual(report["exit_code"], 79)
                self.assertEqual(report["samples"], 1)
                self.assertEqual(report["event_counts"]["ERROR"], 1)
                self.assertEqual(m.recover(Path(temp))["runs"]["main"]["integrity"], "ok")

    def test_five_hours_of_samples(self):
        r = Recording(":memory:")
        self.addCleanup(r.db.close)
        for t in range(0, 18001, 5):
            data = snapshot(t, t * 10)
            data["resources"]["processorTime"] = str(timedelta(seconds=t))
            r.add(dict(sec=t, utc=data["sampledAt"], **performance(data)))
        summary = r.summary()
        self.assertEqual(summary["samples"], 3601)
        self.assertEqual(summary["actions"], 180000)
        self.assertEqual(summary["cpu_ms_per_action"], 100)
        self.assertEqual(summary["metrics"]["actions_s"]["p95"], 10)

    def test_rates_and_resets(self):
        r = Recording(":memory:")
        self.addCleanup(r.db.close)
        for t, n, f in [(0, 100, 0), (5, 120, 1), (10, 4, 0), (15, 20, 0)]:
            r.add(dict(sec=t, utc="test", **performance(snapshot(t, n, f))))
        summary = r.summary()
        self.assertEqual((summary["actions"], summary["failures"], summary["checkpoints"]), (36, 1, 1))
        self.assertEqual(summary["metrics"]["actions_s"]["max"], 4)
        self.assertEqual(summary["metrics"]["delay_ms"]["max"], 1)
        self.assertEqual(summary["event_counts"], {"BOT": 1, "RESET": 2})
        self.assertEqual(r.db.execute("SELECT write_ms FROM checkpoints").fetchone()[0], 51)
        self.assertEqual(r.db.execute("SELECT actions FROM minutes").fetchone()[0], 36)
        self.assertNotIn("sensitive-data", clean("Bearer sensitive-data"))
        self.assertEqual(log_event("19:11:12 [WARN] backlog", True), ("WARN", "backlog"))

    def test_admin_session_renewal(self):
        instance = Mock(admin_port=26103, secret="test")
        admin = m.Admin(Mock(**{"poll.return_value": None}), instance)
        admin.cookies["session"] = "expired"
        replies = [(401, "", b""), (200, "", b'<input name="__RequestVerificationToken" value="nonce">'),
                   (302, "/", b""), (200, "", b'{"ok":1}')]
        with patch.object(m, "request", side_effect=replies) as req:
            self.assertEqual(admin.get("performance"), {"ok": 1})
            self.assertEqual(req.call_args_list[2].args[-1]["__RequestVerificationToken"], "nonce")

    def test_isolated_pair(self):
        class FakeAdmin:
            def __init__(self, process, instance):
                self.instance = instance
                self.step = 0
                self.count = 10 if instance.name == "main" else 15

            def get(self, route):
                if route == "population":
                    return dict(policy=dict(enabled=True, runWithoutPlayers=True, earnedPvpShips=True, activePilotCap=5000))
                self.step += 1
                return snapshot(self.step * 5, self.step * self.count)

        sequence = []
        seen = []
        def simulate(name, directory, meta):
            instance = Mock(meta=meta, ip="127.0.0.2", admin_port=26103, env={})
            instance.name = name
            instance.data = path
            instance.prepare.return_value = {"world.sqlite":"same"}
            proc = instance.start.return_value
            proc.pid = 1
            proc.stdout = proc.stderr = None
            proc.poll.return_value = None
            def start():
                seen.append(Path(instance.env["EDEN_BENCH_ROSTER"]).read_bytes())
                sequence.append("start "+name)
                return proc
            instance.start.side_effect = start
            return instance

        def stop(proc, admin):
            sequence.append("stop "+admin.instance.name)
            return "stopped"

        def observer(run, done, name):
            self.assertTrue(done.wait(5))
            sequence.append("saved "+name)

        with (tempfile.TemporaryDirectory() as temp, patch.object(m, "drain"),
              patch.object(m, "Admin", FakeAdmin), patch.object(m, "Host") as host,
              patch.object(m, "stop", side_effect=stop),
              patch.object(m, "fleet_roster", return_value=b"".join(f"{i}\n".encode() for i in range(1, m.PVP_TARGET + 1))),
              patch.object(m, "world_stats", return_value={"version": 322, "FirstSortieAt":1215}),
              patch.object(m,"Instance",side_effect=simulate), patch.object(m,"watch",side_effect=observer),
              patch.object(m,"summarize",return_value={"healthy": True}), patch.object(m,"preflight"),
              patch.object(m,"inputs",return_value=([],{"FirstSortieAt":0})), patch.object(m,"BUILDS",Path(temp)/"builds")):
            path = Path(temp)
            host.return_value.sample.return_value = {}
            self.addCleanup(m.STOP.clear)
            self.assertTrue(m.pair(path, SimpleNamespace(seconds=.1,interval=1,keep_worlds=False,market_pvp=False),
                                   {n: dict(sha=n,backport=n=="main") for n in m.ORDER}))
            self.assertEqual(sequence, ["start main","stop main","saved main","start development",
                                        "stop development","saved development"])
            summary = json.loads((path / "agent.json").read_text())
            self.assertEqual(len(set(seen[0].splitlines())),1215)
            self.assertEqual(seen[0],seen[1])
            self.assertEqual(summary["pvp"]["target"],1215)
            self.assertEqual(summary["runs"]["development"]["pvp_check"]["multiplier"],3)
            self.assertTrue(summary["runs"]["main"]["pvp_check"]["tripled"])
            summary["duration_s"] = 7200
            second = path / "development" / "agent.json"
            report = json.loads(second.read_text())
            report["final_world"]["FirstSortieAt"] = 1214
            m.save_json(second,report)
            self.assertFalse(m.compare(path,summary))
            self.assertFalse(summary["runs"]["development"]["pvp_check"]["tripled"])
            self.assertEqual(summary["development_minus_main"]["actions_s"]["avg"], 1)
            for name in ("main", "development"):
                with closing(sqlite3.connect(path / name / "metrics.sqlite")) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM samples").fetchone()[0], 2)

    def test_interruption_does_not_start_second_build(self):
        self.addCleanup(m.STOP.clear)
        def interrupt(run):
            m.STOP.set()
            run.info.update(shutdown="stopped",final_world={"version":322})
            run.report("interrupted")
            run.record.db.close()
            return "interrupted"
        def instance(name, directory, meta):
            item = Mock(env={},meta=meta,ip="localhost",admin_port=1)
            item.name = name
            item.prepare.return_value = {}
            return item
        with (tempfile.TemporaryDirectory() as temp, patch.object(m, "Instance",side_effect=instance),
              patch.object(m,"BUILDS",Path(temp)/"builds"), patch.object(m,"watch"),
              patch.object(m,"summarize",return_value={"healthy":True}), patch.object(m,"inputs",return_value=([],{})),
              patch.object(m.Run, "run",interrupt)):
            path = Path(temp)
            self.assertFalse(m.pair(path,SimpleNamespace(seconds=7200,interval=5,keep_worlds=False,market_pvp=True),
                                    {n: dict(sha=n,backport=n=="main") for n in m.ORDER}))
            info = json.loads((path/"agent.json").read_text())
            self.assertEqual(info["not_started"], ["development"])
            self.assertEqual(info["runs"]["main"]["state"], "interrupted")
            self.assertFalse((path/"development").exists())
            self.assertFalse((path/"pvp-pilots.txt").exists())


if __name__ == "__main__":
    unittest.main()
