"""Local, incremental Eden recording. All times are UTC or elapsed seconds from ready."""
import json
import math
import re
import sqlite3
from datetime import datetime, timezone


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def save_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)


def clean(message):
    line = " ".join(str(message).split())
    if re.search(r"(?i)password|passwd|secret|token|cookie|authorization|bearer|dpapi|api[-_]?key|\\profile\\|://[^/ ]+@", line):
        return "[sensitive line omitted]"
    return re.sub(r"(?i)[a-z]:\\users\\[^\\ ]+", "<user>", line)[:500]


def ms(value):
    if value is None:
        return None
    hours, minutes, seconds = value.split(":")
    days, _, hours = hours.rpartition(".")
    return round((((int(days or 0) * 24 + int(hours)) * 60 + int(minutes)) * 60 + float(seconds)) * 1000, 4)


def group_key(line):
    return re.sub(r"\b(?:[a-f0-9-]{16,}|\d+(?:\.\d+)?)\b", "#", line, flags=re.I)[:160]


def log_event(line, stderr):
    line = line.strip()
    if not line or line.startswith("at "):
        return None
    level = re.match(r"^(?:\d\d:\d\d:\d\d )?\[(\w+)\] (.*)", line)
    if level:
        kind, line = level.groups()
    else:
        kind = "ERROR" if stderr else "INFO"
    if line.startswith("Dropped "):
        kind = "DROPPED"
    elif kind not in ("WARN", "ERROR", "FATAL", "CRITICAL"):
        if not re.search(r"(?i)\b(error|failed|failure|exception|timeout|fatal|unhandled)\b", line):
            return None
        kind = "SUSPECT"
    return kind, clean(line)


def population(data):
    regions = data.get("regionalConflicts", [])
    groups = [g for r in regions for g in r["groups"]]
    operations = [op for r in regions for op in r["operations"]]
    return dict(
        policy={k: v for k, v in data["policy"].items() if isinstance(v, (int, float, bool))},
        regions=len(regions), groups=len(groups), kills=sum(g["kills"] for g in groups),
        losses=sum(g["losses"] for g in groups), reports=sum(len(r["reports"]) for r in regions),
        operations=len(operations), active=sum(op["status"] in (0, "Active") for op in operations),
        objectives=[dict(region=r["regionId"], system=op["targetSystemId"], objective=op["objective"],
                         status=op["status"]) for r in regions for op in r["operations"]],
    )


def performance(snapshot):
    res = snapshot["resources"]
    capsuleers = snapshot.get("capsuleers") or {}
    bot = capsuleers.get("runtime") or {}
    pop = bot.get("population") or {}
    pop.pop("worldSeed", None)
    if bot.get("lastFailure"):
        bot["lastFailure"] = clean(bot["lastFailure"])
    for item in bot.get("blocked", []):
        item["reason"] = clean(item["reason"])
    frames = [f for f in snapshot.get("frameHistory", []) if f["count"]]
    return dict(
        sampled=snapshot["sampledAt"], cpu_pct=snapshot.get("cpuPercent"), cpu_ms=ms(res.get("processorTime")),
        rss_mb=res["workingSetBytes"] / 2**20, private_mb=res["privateMemoryBytes"] / 2**20,
        heap_mb=res["managedMemoryBytes"] / 2**20, alloc_bps=snapshot.get("allocatedBytesPerSecond"),
        gc0=res["gen0Collections"], gc1=res["gen1Collections"], gc2=res["gen2Collections"],
        threads=res["processThreads"], pool=res["threadPoolThreads"], pending=res["pendingWorkItems"],
        sessions=snapshot["activeSessions"], save_failed=int(snapshot["checkpointFailed"]),
        frame_max_120s_ms=max((f["maximumMilliseconds"] for f in frames), default=None),
        frame_delay_120s_ms=max((f["maximumStartDelayMilliseconds"] for f in frames), default=None),
        agents=pop.get("agents"), enabled=pop.get("enabledAgents"), scheduled=bot.get("scheduledAgents"),
        waiting=bot.get("waitingBackgroundStarts"), materialized=capsuleers.get("materializedPilots"),
        jobs=bot.get("jobs"), due=bot.get("dueJobs"), actions=bot.get("completedActions"),
        failures=bot.get("failures"), overruns=bot.get("budgetOverruns"),
        delay_ms=bot["oldestDelayTicks"] / 10000 if bot else None,
        turn_ms=ms(bot.get("lastTurn")), update_ms=ms(bot.get("lastUpdate")),
        simulation_ms=ms(bot.get("lastSimulation")), presentation_ms=ms(bot.get("lastPresentation")),
        blocked=sum(b["agents"] for b in bot.get("blocked", [])) if bot else None,
        snapshot=compact(snapshot),
    )


SCHEMA = """
CREATE TABLE samples (
    id INTEGER PRIMARY KEY, utc TEXT, sec REAL, api_ms REAL, perf_ms REAL,
    host_cpu_pct REAL, free_ram_mb REAL, free_disk_mb REAL, handles INTEGER,
    read_bytes INTEGER, write_bytes INTEGER, read_bps REAL, write_bps REAL,
    sampled TEXT, cpu_pct REAL, cpu_ms REAL, rss_mb REAL, private_mb REAL, heap_mb REAL, alloc_bps REAL,
    gc0 INTEGER, gc1 INTEGER, gc2 INTEGER, threads INTEGER, pool INTEGER, pending INTEGER,
    sessions INTEGER, save_failed INTEGER, frame_max_120s_ms REAL, frame_delay_120s_ms REAL,
    agents INTEGER, enabled INTEGER, scheduled INTEGER, waiting INTEGER, materialized INTEGER,
    jobs INTEGER, due INTEGER, actions INTEGER, failures INTEGER, overruns INTEGER, delay_ms REAL,
    turn_ms REAL, update_ms REAL, simulation_ms REAL, presentation_ms REAL, blocked INTEGER,
    action_delta INTEGER, actions_s REAL, failure_delta INTEGER, overrun_delta INTEGER, snapshot TEXT
);
CREATE INDEX timeline ON samples(sec);
CREATE TABLE events (utc TEXT, sec REAL, kind TEXT, signature TEXT, message TEXT, n INTEGER);
CREATE INDEX event_time ON events(sec);
CREATE TABLE checkpoints (generation INTEGER, completed TEXT PRIMARY KEY, sec REAL, wait_ms REAL,
    capture_ms REAL, copy_ms REAL, projection_ms REAL, write_ms REAL, bytes INTEGER);
CREATE TABLE conflicts (sec REAL, regions INTEGER, groups_count INTEGER, kills INTEGER,
    losses INTEGER, reports INTEGER, operations INTEGER, active INTEGER, details TEXT);
CREATE VIEW minutes AS SELECT cast(sec/60 AS INTEGER) AS minute, min(utc) AS start_utc, count(*) AS samples,
    count(sampled) AS ok, round(avg(cpu_pct),2) AS cpu_avg, round(max(cpu_pct),2) AS cpu_max,
    round(max(private_mb),1) AS private_max_mb, round(max(heap_mb),1) AS heap_max_mb,
    max(pending) AS pending_max, max(due) AS due_max, max(delay_ms) AS delay_max_ms,
    sum(action_delta) AS actions, sum(failure_delta) AS failures, sum(overrun_delta) AS overruns,
    max(sessions) AS sessions, max(save_failed) AS save_failed FROM samples GROUP BY minute;
CREATE VIEW issues AS SELECT kind, signature, sum(n) AS total, min(sec) AS first_sec, max(sec) AS last_sec
    FROM events GROUP BY kind, signature;
"""


class Recording:
    def __init__(self, path, *, existing=False):
        if existing:
            # Opening a hot rollback journal may require SQLite to finish recovery.
            self.db = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=rw", uri=True)
            self.db.execute("PRAGMA query_only=ON")
        else:
            self.db = sqlite3.connect(path)
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript(SCHEMA)
        self.db.row_factory = sqlite3.Row
        self.prev = {}
        self.last_io = {}
        self.last_error = None

    def event(self, sec, kind, message, n=1, stamp=None):
        msg = clean(message)
        self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)",
                        (stamp or utc(), sec, kind, group_key(msg), msg, n))

    def conflicts(self, sec, data):
        detail = population(data)
        self.db.execute("INSERT INTO conflicts VALUES(?,?,?,?,?,?,?,?,?)",
                        (sec, *(detail[k] for k in ("regions", "groups", "kills", "losses", "reports",
                                                 "operations", "active")), compact(detail)))
        return detail["policy"]

    def add(self, row):
        sec = row["sec"]
        if "read_bytes" in row:
            if self.last_io and sec > self.last_io["sec"]:
                for key in ("read", "write"):
                    field = key + "_bytes"
                    row[key+"_bps"] = (row[field] - self.last_io[field]) / (sec - self.last_io["sec"])
            self.last_io = row
        if row.get("sampled"):
            snapshot = json.loads(row["snapshot"])
            cp = snapshot.get("lastCheckpoint")
            if cp:
                self.db.execute("INSERT OR IGNORE INTO checkpoints VALUES(?,?,?,?,?,?,?,?,?)",
                                (cp["generation"], cp["completedAt"], sec, *(ms(cp[k]) for k in
                                 ("wait", "capture", "copy", "projection", "write")), cp["bytes"]))
            if row["save_failed"] and not self.prev.get("save_failed"):
                self.event(sec, "SAVE", "Checkpoint failed")
            if row["actions"] is not None:
                if self.prev.get("actions") is not None:
                    dt = (datetime.fromisoformat(row["sampled"]) - datetime.fromisoformat(self.prev["sampled"])).total_seconds()
                    for key in ("action", "failure", "overrun"):
                        field = key + "s"
                        if row.get(field) is None or self.prev.get(field) is None:
                            continue
                        delta = row[field] - self.prev[field]
                        if delta < 0:
                            self.event(sec, "RESET", field)
                        elif dt > 0:
                            row[key + "_delta"] = delta
                    if dt > 0 and "action_delta" in row:
                        row["actions_s"] = row["action_delta"] / dt
                error = snapshot["capsuleers"]["runtime"].get("lastFailure")
                if row.get("failure_delta") or (error and error != self.last_error):
                    self.event(sec, "BOT", error or "Action failed", row.get("failure_delta") or 1)
                self.last_error = error
            if row["sampled"] != self.prev.get("sampled"):
                self.prev = row
        fields = ",".join(row)
        self.db.execute(f"INSERT INTO samples ({fields}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()))
        self.db.commit()

    def summary(self):
        def rows(query):
            return [dict(r) for r in self.db.execute(query)]
        result = rows("""SELECT count(*) samples,count(sampled) perf_ok,count(api_ms) ready_ok,
            count(actions) bot_samples,max(sec) last_sec,sum(action_delta) actions,sum(failure_delta) failures,
            min(enabled) min_enabled,max(enabled) max_enabled,max(scheduled) max_scheduled,
            min(CASE WHEN scheduled=enabled AND waiting=0 THEN sec END) fully_scheduled_sec,
            round(max(cpu_ms)-min(cpu_ms),2) cpu_ms,
            round((max(cpu_ms)-min(cpu_ms))/nullif(sum(action_delta),0),5) cpu_ms_per_action,
            max(gc0)-min(gc0) gc0,max(gc1)-min(gc1) gc1,max(gc2)-min(gc2) gc2,
            sum(overrun_delta) overruns,max(sessions) max_sessions, max(save_failed) save_failed,
            (SELECT count(*) FROM checkpoints) checkpoints FROM samples""")[0]
        result["issues"] = rows("SELECT * FROM issues ORDER BY total DESC LIMIT 10")
        result["event_counts"] = {r[0]: r[1] for r in self.db.execute("SELECT kind,sum(n) FROM events GROUP BY kind")}
        result["worst_minutes"] = rows("SELECT * FROM minutes ORDER BY failures DESC,delay_max_ms DESC LIMIT 5")
        result["metrics"] = {}
        keys = ("cpu_pct", "host_cpu_pct", "private_mb", "rss_mb", "heap_mb", "alloc_bps", "pending",
                    "api_ms", "perf_ms", "read_bps", "write_bps", "actions_s", "delay_ms", "turn_ms",
                    "update_ms", "simulation_ms", "presentation_ms", "due", "waiting", "blocked", "frame_delay_120s_ms",
                    "handles", "threads", "pool", "scheduled", "materialized", "free_ram_mb", "free_disk_mb")
        # A single pass avoids rereading pages containing large frame histories for each metric.
        data = list(self.db.execute(f"SELECT sec,{','.join(keys)} FROM samples ORDER BY id"))
        for i, key in enumerate(keys, 1):
            points = [(row[i], row[0]) for row in data if row[i] is not None]
            if points:
                values = sorted(x[0] for x in points)
                peak = max(points, key=lambda x: x[0])
                result["metrics"][key] = {k: round(v, 3) for k, v in dict(
                    first=points[0][0], last=points[-1][0], avg=sum(values)/len(values),
                    p50=values[math.ceil(.5*len(values))-1], p95=values[math.ceil(.95*len(values))-1],
                    p99=values[math.ceil(.99*len(values))-1], max=peak[0], peak_sec=peak[1]).items()}
        return result
