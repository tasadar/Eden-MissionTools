"""Compare two isolated Eden builds from a standalone Windows console."""
import argparse
import ctypes as ct
import hashlib
import http.client
import json
import os
import queue
import secrets
import socket
import sqlite3
from collections import Counter
from contextlib import closing
import tempfile
from concurrent.futures import ThreadPoolExecutor
import shutil
import signal
import subprocess as sp
import sys
import threading
import time
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode

from eden_metrics import Recording, log_event, performance, save_json, utc
from bot_activity import watch, render_saved, NAMES
from eden_events import summarize

TOOLS = Path(__file__).resolve().parent
ROOT = next((p for p in TOOLS.parents if (p / "Start-Eden.cmd").is_file()),
            Path(__file__).resolve().parents[1])
BUILDS = ROOT / "Server/artifacts/compare-eden-5h/builds"
BASE = ROOT / "Server/artifacts/performance"
SEED = BUILDS.parent / "seed-5000"
PILOTS = 5000
# Distinct pilots with a first PvP sortie in 20261231-013020, development and main.
PVP_BASELINE = {"development": 405, "main": 404}
PVP_TARGET = 3 * max(PVP_BASELINE.values())
FIT = "c0263809920e1b00db2d7cfe41f5fe8eaf1741d8"
PS = Path(os.environ.get("SystemRoot", "")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
STOP = threading.Event()
ORDER = NAMES


def progress(*args, **kwargs):
    # Classic Windows consoles block WriteConsole during text selection.
    # Persist samples and skip optional console output while the user is selecting text.
    if sys.stdout.isatty():
        selection = (ct.c_uint32 * 4)()
        if ct.windll.kernel32.GetConsoleSelectionInfo(selection) and selection[0] & 1:
            return
    print(*args, **kwargs)


def shell(command, timeout=30):
    proc = sp.run([PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                   "$ErrorActionPreference='Stop';" + command], cwd=ROOT, timeout=timeout,
                  stdout=sp.PIPE, stderr=sp.PIPE)
    if proc.returncode:
        raise RuntimeError("PowerShell check failed (%d)" % proc.returncode)
    return proc.stdout.strip()


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def preflight():
    if (ROOT / "Client/.eden-client-ready").read_text().strip() != "3662168":
        raise RuntimeError("Check client build 3662168")
    if shell("if(Get-Process Eden.Server,exefile -ErrorAction SilentlyContinue){'busy'}"):
        raise RuntimeError("Close the game and stop Eden normally before recording")
    if shutil.disk_usage(ROOT).free < 10 * 1024**3:
        raise RuntimeError("Less than 10 GiB free on the Eden drive")
    manifest = json.loads((BUILDS / "builds.json").read_text(encoding="utf-8-sig"))
    for name in ("development", "main"):
        meta = manifest[name]
        ref = "tasadar/development" if name == "development" else "main"
        head = sp.check_output(["git", "-c", "safe.directory=" + (ROOT / "Server").as_posix(),
                                "-C", ROOT / "Server", "rev-parse", ref], text=True).strip()
        if head != meta["sha"]:
            raise RuntimeError(f"Rebuild {ref}: branch moved from {meta['sha'][:10]} to {head[:10]}")
        if meta["fit"] != FIT or meta["passed"] != 4:
            raise RuntimeError("No verified bot fit test")
        if meta["backport"] != (name == "main") or meta.get("probes") != digest(TOOLS / "benchmark_probes.py"):
            raise RuntimeError(f"Unverified benchmark probes: {name}")
        for file, expected in meta["files"].items():
            if digest(BUILDS / name / file) != expected:
                raise RuntimeError(f"Build mismatch: {name}/{file}")
    return manifest


class Instance:
    def __init__(self, name, directory, meta):
        self.name = name
        self.meta = meta
        self.exe = BUILDS / name / "Eden.Server.exe"
        self.data = directory / name
        self.data.mkdir()
        self.ip, self.base = ("127.0.0.2", 26100) if name == "development" else ("127.0.0.3", 26200)
        self.admin_port = self.base + 3
        self.secret = secrets.token_urlsafe(32)
        self.env = os.environ.copy()
        dotnet = str(ROOT / "dotnet")
        self.env.update(DOTNET_ROOT=dotnet, DOTNET_ROOT_X64=dotnet, EDEN_DATA_DIR=str(self.data),
                        EDEN_PYTHON=sys.executable, PATH=dotnet + os.pathsep + self.env["PATH"])
        for key in ("EDEN_VERBOSE_LOGGING", "EDEN_TRACE_PERFORMANCE", "EDEN_TRACE_MOTION",
                    "EDEN_BOT_COMBAT_LOG", "EDEN_BOT_COMBAT_PILOTS", "EDEN_ADMIN_ORIGIN", "EDEN_BENCH_EVENTS",
                    "EDEN_BENCH_ROSTER"):
            self.env.pop(key, None)
        self.config = self.data / "launcher.json"

    def check_ports(self):
        for host, port in [(self.ip, 5222), (self.ip, self.base), (self.ip, self.base+1),
                           (self.ip, self.base+2), ("127.0.0.1", self.admin_port)]:
            with socket.socket() as sock:
                sock.bind((host, port))

    def prepare(self, sources):
        self.check_ports()
        for source in sources:
            shutil.copyfile(source, self.data / source.name)
        save_json(self.config, dict(ListenAddress=self.ip, GamePort=self.base, GatewayPort=self.base+1,
                                    ApiPort=self.base+2, GameAddress=f"{self.ip}:{self.base}",
                                    GatewayAddress=f"http://{self.ip}:{self.base+1}"))
        # Provision a disposable account on this copy only. Never read or copy the player's credentials.
        proc = sp.run([self.exe, "--set-admin-password", "admin", "--admin-password-stdin"],
                      env=self.env, cwd=self.exe.parent, input=((self.secret+"\n")*2).encode(),
                      stdout=sp.PIPE, stderr=sp.PIPE, timeout=60, creationflags=sp.CREATE_NO_WINDOW)
        if proc.returncode or not (self.data / "world.sqlite.administrators.json").is_file():
            raise RuntimeError(f"Cannot provision temporary administrator for {self.name}")
        return {p.name: digest(self.data / p.name) for p in sources}

    def start(self):
        info = sp.STARTUPINFO()
        info.dwFlags |= sp.STARTF_USESHOWWINDOW
        info.wShowWindow = sp.SW_HIDE
        return sp.Popen([self.exe, "--config", self.config, "--admin-port", str(self.admin_port)],
                        cwd=self.exe.parent, env=self.env, creationflags=sp.CREATE_NEW_CONSOLE,
                        startupinfo=info, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)

    def verify(self, pid):
        shell(r"""
        $server=Get-Process -Id %d
        $dir="$PWD\Server\artifacts\compare-eden-5h\builds\%s"
        if($server.Path -ne "$dir\Eden.Server.exe" -or
           !($server.Modules | Where-Object FileName -eq "$dir\Eden.Protocol.dll")){exit 11}
        """ % (pid, self.name))
        net = sp.check_output([PS.parents[2] / "netstat.exe", "-ano", "-p", "tcp"])
        sockets = {fields[1].decode("ascii") for line in net.splitlines()
                   if len(fields := line.split()) == 5 and fields[-1] == str(pid).encode()}
        if not {f"127.0.0.1:{self.admin_port}", f"{self.ip}:{self.base+2}", f"{self.ip}:5222"} <= sockets:
            raise RuntimeError("Unexpected server port owner")

    def ready(self):
        code, _, body = request(self.base + 2, "/api/v1/server", host=self.ip)
        if code != 200:
            return False
        info = json.loads(body)
        return (info["serverId"], int(info["clientBuild"]), info["worldStatus"]) == ("eden-local", 3662168, "ready")


class Token(HTMLParser):
    value = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "input" and fields.get("name") == "__RequestVerificationToken":
            self.value = fields.get("value")


def request(port, path, cookies=None, form=None, host="127.0.0.1"):
    # Fixed loopback host, no proxy and no redirects.
    conn = http.client.HTTPConnection(host, port, timeout=4)
    headers = {}
    if cookies:
        headers["Cookie"] = cookies.output(header="", sep=";").strip()
    if form:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        conn.request("POST" if form else "GET", path, urlencode(form) if form else None, headers)
        res = conn.getresponse()
        if cookies is not None:
            for name, value in res.getheaders():
                if name.lower() == "set-cookie":
                    cookies.load(value)
        return res.status, res.getheader("Location"), res.read()
    finally:
        conn.close()


class Admin:
    def __init__(self, process, instance):
        self.instance = instance
        self.process = process
        self.cookies = SimpleCookie()
        self.next_login = 0

    def login(self):
        if time.monotonic() < self.next_login:
            raise RuntimeError("Login cooldown")
        self.next_login = time.monotonic() + 30
        self.instance.verify(self.process.pid)
        self.cookies.clear()
        code, _, html = request(self.instance.admin_port, "/login", self.cookies)
        token = Token()
        token.feed(html.decode())
        if code != 200 or not token.value or self.process.poll() is not None:
            raise RuntimeError("Admin login unavailable")
        code, location, _ = request(self.instance.admin_port, "/session/login", self.cookies,
                                     {"name": "admin", "password": self.instance.secret, "__RequestVerificationToken": token.value})
        if code != 302 or location != "/":
            raise RuntimeError("Admin login rejected")

    def get(self, name):
        if not self.cookies:
            self.login()
        path = "/api/admin/" + name
        code, _, data = request(self.instance.admin_port, path, self.cookies)
        if code == 401:
            self.login()
            code, _, data = request(self.instance.admin_port, path, self.cookies)
        if code != 200:
            raise RuntimeError(f"{name} HTTP {code}")
        return json.loads(data)


class Host:
    def __init__(self, pid):
        self.k = ct.WinDLL("kernel32", use_last_error=True)
        self.k.OpenProcess.restype = ct.c_void_p
        self.handle = ct.c_void_p(self.k.OpenProcess(0x1000, False, pid))
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        self.prev = None

    def sample(self):
        mem = (ct.c_uint32 * 16)(64)
        io = (ct.c_uint64 * 6)()
        count = ct.c_uint32()
        idle, kernel, user = (ct.c_uint64() for _ in range(3))
        if not (self.k.GlobalMemoryStatusEx(mem) and self.k.GetProcessIoCounters(self.handle, io)
                and self.k.GetProcessHandleCount(self.handle, ct.byref(count))
                and self.k.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user))):
            raise ct.WinError(ct.get_last_error())
        total = kernel.value + user.value
        cpu = None
        if self.prev and total > self.prev[0]:
            cpu = 100 * (1 - (idle.value - self.prev[1]) / (total - self.prev[0]))
        self.prev = (total, idle.value)
        return dict(host_cpu_pct=cpu, free_ram_mb=(mem[4] + (mem[5] << 32)) / 2**20,
                    free_disk_mb=shutil.disk_usage(ROOT).free / 2**20, handles=count.value,
                    read_bytes=io[3], write_bytes=io[4])

    def close(self):
        self.k.CloseHandle(self.handle)


def drain(pipe, stderr, messages):
    with pipe:
        while line := pipe.readline(65536):
            event = log_event(line.decode("utf-8", "replace"), stderr)
            if event:
                try:
                    messages.put_nowait((time.monotonic(), utc(), *event))
                except queue.Full:
                    messages.dropped += 1


def stop(process, admin):
    if process.poll() is not None:
        return "already_exited"
    while process.poll() is None and admin.cookies:
        try:
            if not admin.get("performance")["activeSessions"]:
                break
        except Exception:
            # The isolated listeners have no launcher. Never stop while a game client runs.
            if not shell("if(Get-Process exefile -ErrorAction SilentlyContinue){'busy'}"):
                break
        progress("Ожидаю отключения сессий...", flush=True)
        time.sleep(10)
    if process.poll() is not None:
        return "already_exited"
    name = admin.instance.name
    progress(f"{name}: штатная остановка и сохранение...", flush=True)
    shell(r"& .\MissionTools\Stop-MissionServer.ps1 -Benchmark %s -ExpectedProcessId %d" % (name, process.pid), 145)
    process.wait(timeout=5)
    return "stopped" if process.returncode == 0 else "exit_error"


def problem(exc):
    # Never include HTTP bodies, headers, PowerShell arguments or untrusted tracebacks.
    return str(exc) if type(exc) is RuntimeError else type(exc).__name__


class Run:
    def __init__(self, path, duration, interval, instance):
        path.mkdir()
        self.instance = instance
        instance.env["EDEN_BENCH_EVENTS"] = str(path / "events.jsonl")
        self.path = path
        self.duration = duration
        self.interval = interval
        self.info = dict(schema=1, started=utc(), duration_s=duration, interval_s=interval,
                         client_build=3662168, server="eden-local", build=instance.meta, label=instance.name, ip=instance.ip, admin_port=instance.admin_port,
                         database="metrics.sqlite", guide="MissionTools/Knowledge/Performance.md")
        self.record = Recording(path / "metrics.sqlite")
        self.messages = queue.Queue(4096)
        self.messages.dropped = 0
        self.zero = None

    def elapsed(self):
        return round(time.monotonic() - self.zero, 3) if self.zero else None

    def flush(self):
        for _ in range(self.messages.qsize()):
            t, stamp, kind, line = self.messages.get_nowait()
            self.record.event(round(t - self.zero, 3) if self.zero else None, kind, line, stamp=stamp)
        self.record.db.commit()

    def report(self, state):
        self.flush()
        self.info.update(state=state, updated=utc(), collector_dropped=self.messages.dropped)
        save_json(self.path / "agent.json", {**self.info, **self.record.summary()})

    def collect(self, process, admin, host):
        deadline = time.monotonic() + 480
        while not STOP.is_set():
            if process.poll() is not None:
                raise RuntimeError("Server exited during startup")
            if time.monotonic() >= deadline:
                raise RuntimeError("Timeout waiting for ready")
            try:
                if self.instance.ready():
                    break
            except (OSError, http.client.HTTPException, ValueError):
                pass
            STOP.wait(2)
        if STOP.is_set():
            return "interrupted"
        baseline = performance(admin.get("performance"))
        if baseline["actions"] is None:
            raise RuntimeError("Bot diagnostics unavailable")
        policy = admin.get("population")["policy"]
        if not all(policy.get(k) for k in ("enabled", "runWithoutPlayers", "earnedPvpShips")):
            raise RuntimeError("Unattended bot purchases are disabled")
        if policy.get("activePilotCap") != PILOTS or baseline["enabled"] != PILOTS:
            raise RuntimeError(f"Expected {PILOTS} enabled pilots, got {baseline['enabled']}")
        self.info.update(ready=utc(), startup_s=round(time.monotonic() - self.started, 2))
        self.report("ready")
        self.zero = time.monotonic()
        self.info["measuring_from"] = utc()
        progress(f"{self.instance.name} Eden 3662168 ready, PID {process.pid}, {PILOTS} ботов. Ctrl+C — досрочно завершить замер.", flush=True)
        due = next_report = next_population = 0
        while not STOP.is_set():
            if process.poll() is not None:
                raise RuntimeError("Server exited during measurement")
            t = self.elapsed()
            if t < due:
                STOP.wait(min(due - t, 1))
                continue
            row = dict(utc=utc(), sec=t)
            try:
                row.update(host.sample())
            except OSError as exc:
                self.record.event(t, "HOST", problem(exc))
            for name in ("ready", "performance"):
                then = time.monotonic()
                try:
                    if name == "ready":
                        if not self.instance.ready():
                            raise RuntimeError("World not ready")
                        row["api_ms"] = (time.monotonic() - then) * 1000
                    else:
                        data = admin.get(name)
                        row["perf_ms"] = (time.monotonic() - then) * 1000
                        row.update(performance(data))
                except Exception as exc:
                    self.record.event(t, "PROBE", name + " " + problem(exc))
            self.record.add(row)
            self.flush()
            if t >= next_population or t >= self.duration:
                try:
                    policy = self.record.conflicts(t, admin.get("population"))
                    self.info["bot_policy"] = policy
                    if next_population == 0 and not (policy.get("enabled") and policy.get("runWithoutPlayers")):
                        self.record.event(t, "POLICY", "Bots may be paused without players")
                except Exception as exc:
                    self.record.event(t, "POPULATION", problem(exc))
                next_population = (t // 300 + 1) * 300
            if t >= next_report:
                self.report("running")
                progress(f"{self.instance.name} {t:.0f}/{self.duration} с | CPU {row.get('cpu_pct')} % | "
                      f"действий {row.get('actions')} | в очереди {row.get('due')} | "
                      f"сбоев ботов {row.get('failures')}", flush=True)
                next_report = (t // 60 + 1) * 60
            if t >= self.duration:
                return "completed"
            due += self.interval
            while due < self.elapsed() and due < self.duration:
                self.info["missed_ticks"] = self.info.get("missed_ticks", 0) + 1
                due += self.interval
            due = min(due, self.duration)
        return "interrupted"

    def run(self):
        process = host = None
        threads = []
        state = "failed"
        try:
            self.report("starting")
            self.started = time.monotonic()
            process = self.instance.start()
            admin = Admin(process, self.instance)
            self.info["pid"] = process.pid
            self.report("starting")
            for pipe in (process.stdout, process.stderr):
                thread = threading.Thread(target=drain, args=(pipe, pipe is process.stderr, self.messages), daemon=True)
                thread.start()
                threads.append(thread)
            host = Host(process.pid)
            state = self.collect(process, admin, host)
        except Exception as exc:
            STOP.set()
            self.info["error"] = problem(exc)
            progress("Ошибка замера:", problem(exc), flush=True)
        finally:
            self.info["measured_s"] = self.elapsed()
            if process:
                try:
                    self.info["shutdown"] = stop(process, admin)
                except Exception as exc:
                    self.info["shutdown"] = problem(exc)
                    print(f"Проверьте MissionTools\\Stop-MissionServer.ps1 -Benchmark {self.instance.name} -ExpectedProcessId {process.pid}", flush=True)
                self.info["exit_code"] = process.poll()
                if self.info["shutdown"] != "stopped":
                    state = "failed"
                for thread in threads:
                    thread.join(3)
            if host:
                host.close()
            self.info["finished"] = utc()
            if self.info.get("shutdown") == "stopped":
                try:
                    self.info["final_world"] = world_stats(self.instance.data / "world.sqlite")
                except Exception as exc:
                    self.record.event(self.elapsed(), "SAVE_READ", problem(exc))
            try:
                self.report(state)
            finally:
                self.record.db.close()
        return state


def world_stats(path):
    # Read only before launch or after orderly shutdown. Never contend with the live world.
    blocks = ("NoStationMarket", "NoListedFit", "UnsupportedFit", "OwnedShipElsewhere",
              "RestrictedRoute", "Training", "MissingStock", "InsufficientBudget")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        active = " WHERE PilotId NOT IN (SELECT PilotId FROM WorldCapsuleerSuspension)"
        stats = dict(version=db.execute("pragma user_version").fetchone()[0],
                     careers=dict(db.execute("SELECT Career,count(*) FROM WorldCapsuleerAgent" + active + " GROUP BY Career")),
                     jobs=dict(db.execute("SELECT Action,count(*) FROM WorldCapsuleerJob" + active + " GROUP BY Action")),
                     job_sequence=db.execute("SELECT SUM(Sequence) FROM WorldCapsuleerJob" + active).fetchone()[0],
                     elapsed_ticks=db.execute("SELECT ElapsedTicks FROM WorldCapsuleerClock").fetchone()[0],
                     paused=db.execute("SELECT count(*) FROM WorldCapsuleerSuspension").fetchone()[0])
        stats["enabled"] = sum(stats["careers"].values())
        pilots = [json.loads(r[0]) for r in db.execute("SELECT StateJson FROM WorldCapsuleerOrganization" + active)]
        stats["earned_ship_owners"] = sum(bool(p.get("EarnedPvpShipId")) for p in pilots)
        pacing = [p.get("PvpPacing") or {} for p in pilots]
        for field in ("FirstReviewAt", "FirstPurchaseAt", "FirstSortieAt", "LatestLossAt"):
            stats[field] = sum(p.get(field) is not None for p in pacing)
        stats["purchase_blocks"] = Counter(blocks[b] if isinstance(b, int) and 0 <= b < len(blocks) else str(b)
                                           for p in pacing if (b := p.get("PurchaseBlock")) is not None)
        return stats


def compare(path, info):
    reports = {n: json.loads((path / n / "agent.json").read_text(encoding="utf-8"))
               for n in ORDER if (path / n / "agent.json").is_file()}
    info["runs"] = {name: {k: r.get(k) for k in ("state", "shutdown", "error", "samples", "perf_ok", "ready_ok",
                    "actions", "cpu_ms_per_action", "failures", "overruns", "event_counts", "final_world",
                    "min_enabled", "max_enabled", "max_scheduled", "fully_scheduled_sec",
                    "measured_s", "missed_ticks", "telemetry")}
                    for name, r in reports.items()}
    info["development_minus_main"] = {}
    if info.get("pvp", {}).get("mode") == "common_merlin":
        for name, run in info["runs"].items():
            saved = (run.get("final_world") or {}).get("FirstSortieAt")
            if saved is not None:
                flown = saved - info["initial_world"]["FirstSortieAt"]
                run["pvp_check"] = dict(assigned=PVP_TARGET, flown=flown, reference=PVP_BASELINE[name],
                                        multiplier=round(flown/PVP_BASELINE[name], 3),
                                        tripled=flown >= 3*PVP_BASELINE[name])
                progress(f"{name} · вышли в PvP {flown}/{PVP_TARGET} · к прошлому прогону ×{flown/PVP_BASELINE[name]:.2f}")
    info["active"] = None
    info["not_started"] = [n for n in ORDER if n not in reports]
    if len(reports) < 2 or any(r["state"] != "completed" for r in reports.values()):
        info.update(finished=utc(), state="incomplete")
        save_json(path / "agent.json", info)
        return False
    a, b = reports["development"], reports["main"]
    for key in sorted(a["metrics"].keys() & b["metrics"].keys()):
        info["development_minus_main"][key] = {
            stat: round(a["metrics"][key][stat] - b["metrics"][key][stat], 3) for stat in ("avg", "p95", "max")}
    valid = all(r["state"] == "completed" and r["samples"] == r["perf_ok"] == r["ready_ok"] == r["bot_samples"]
                and r["actions"] and not r["max_sessions"] and not r["save_failed"] and not r["collector_dropped"]
                and r["min_enabled"] == r["max_enabled"] == PILOTS
                and not r.get("missed_ticks") and r.get("final_world")
                and not ({"HOST", "POPULATION", "DROPPED", "RESET"} & r["event_counts"].keys())
                for r in reports.values())
    valid = valid and a.get("bot_policy") == b.get("bot_policy") and not info.get("activity_error")
    if info.get("order"):
        valid = valid and all(r.get("telemetry", {}).get("healthy") for r in reports.values())
        if info.get("pvp", {}).get("mode") == "common_merlin" and info["duration_s"] >= 7200:
            valid = valid and all(r.get("pvp_check", {}).get("tripled") for r in info["runs"].values())
        if all(r.get("telemetry", {}).get("healthy") for r in reports.values()):
            dev, main = (r["telemetry"].get("totals", {}) for r in (a, b))
            info["activity_development_minus_main"] = {k: dev[k]-main[k] for k in sorted(dev.keys() & main.keys())}
            phases = [r["telemetry"].get("industry") for r in (a, b)]
            if all(p and p["final"] and p["scope"] == "run" for p in phases):
                dev, main = (p["totals"] for p in phases)
                info["industry_development_minus_main"] = {
                    k: dev[k]-main[k] for k in sorted(dev.keys() & main.keys())}
    info.update(finished=utc(), state="completed" if valid else "review")
    save_json(path / "agent.json", info)
    return valid


def inputs():
    sources = (SEED / "world.sqlite", SEED / "world.sqlite.mods.sqlite", ROOT / "Data/catalog.sqlite")
    if not all(p.is_file() for p in sources):
        raise RuntimeError("Missing world, mods or catalog")
    initial = world_stats(sources[0])
    if initial["version"] != 322 or initial["enabled"] != PILOTS:
        raise RuntimeError(f"Expected a version 322 world with {PILOTS} enabled pilots")
    return sources, initial


def fleet_roster():
    # Prefer idle docked workers with a recorded fit failure. Never assign miners, pods or freight jobs.
    with closing(sqlite3.connect((SEED / "world.sqlite").resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        pilots = [row[0] for row in db.execute("""
            SELECT a.PilotId FROM WorldCapsuleerAgent a
            JOIN WorldPilot p ON p.Id=a.PilotId JOIN WorldShip s ON s.Id=p.ActiveShipId
            JOIN WorldCapsuleerHauler h ON h.PilotId=p.Id JOIN WorldCapsuleerJob j ON j.PilotId=p.Id
            JOIN WorldCapsuleerOrganization o ON o.PilotId=p.Id
            WHERE NOT EXISTS(SELECT 1 FROM WorldCapsuleerSuspension x WHERE x.PilotId=p.Id)
              AND NOT EXISTS(SELECT 1 FROM WorldCapsuleerCommunity c WHERE c.PilotId=p.Id)
              AND json_extract(o.StateJson,'$.PvpPacing.PurchaseBlock')=1
              AND json_extract(o.StateJson,'$.EarnedPvpShipId') IS NULL
              AND s.OwnerId=p.Id AND s.TypeId<>670 AND json_extract(h.Progress,'$.ShipId')=s.Id
              AND json_extract(h.Progress,'$.Freight') IS NULL
              AND json_extract(h.Progress,'$.Journey.Kind') IN (0,1,2)
              AND json_extract(h.Progress,'$.MilitiaPatrol') IS NULL
              AND j.Action IN (2,3,6)
            ORDER BY j.Action=6 DESC, j.DueTicks, a.PilotId LIMIT ?""", (PVP_TARGET,))]
    if len(set(pilots)) != PVP_TARGET:
        raise RuntimeError(f"Only {len(set(pilots))} eligible pilots for {PVP_TARGET} PvP slots")
    return "".join(f"{pilot}\n" for pilot in sorted(pilots)).encode("ascii")


def pair(path, args, builds):
    sources, initial = inputs()
    roster = path / "pvp-pilots.txt"
    fleet = dict(mode="market")
    if not args.market_pvp:
        roster.write_bytes(fleet_roster())
        fleet = dict(mode="common_merlin", target=PVP_TARGET, hull=603, roster=roster.name,
                     sha256=digest(roster), reference="20261231-013020", baseline=PVP_BASELINE)
        progress(f"PvP: {PVP_TARGET} пилотов, общий Merlin при стыковке", flush=True)
    directory = Path(tempfile.mkdtemp(prefix="worlds-", dir=BUILDS.parent))
    info = dict(started=utc(), state="preparing", duration_s=args.seconds, interval_s=args.interval,
                initial_world=initial, builds=builds, guide="MissionTools/Knowledge/Performance.md",
                world_directory=directory.name,
                order=ORDER, total_planned_s=args.seconds * len(ORDER), active=None, pvp=fleet,
                reports=[f"{name}/agent.json" for name in ORDER])
    save_json(path / "agent.json", info)
    instances = [Instance(name, directory, builds[name]) for name in ORDER]
    cleanup = True
    try:
        for i in instances:
            if STOP.is_set():
                return False
            progress(f"{i.name}: {i.meta['sha'][:10]} {'+ fit c026380' if i.meta['backport'] else ''}", flush=True)
            hashes = i.prepare(sources)
            if info.setdefault("input_sha256", hashes) != hashes:
                raise RuntimeError("Unequal input copies")
        if STOP.is_set():
            return False
        info.update(state="running", activity="bots.html", runs={})
        cleanup = False
        with ThreadPoolExecutor(max_workers=1) as observer:
            for index, instance in enumerate(instances, 1):
                if STOP.is_set():
                    break
                name = instance.name
                if index > 1:
                    preflight()
                    instance.check_ports()
                if STOP.is_set():
                    break
                if not args.market_pvp:
                    if digest(roster) != fleet["sha256"]:
                        raise RuntimeError("PvP roster changed during measurement")
                    instance.env["EDEN_BENCH_ROSTER"] = str(roster)
                info.update(active=name, stage=index)
                save_json(path / "agent.json", info)
                progress(f"Этап {index}/2 · {name} · {args.seconds} с после ready", flush=True)
                run = Run(path / name, args.seconds, args.interval, instance)
                run.info["pvp"] = fleet
                done = threading.Event()
                watcher = observer.submit(watch, path, done, name)
                try:
                    state = run.run()
                finally:
                    done.set()
                try:
                    watcher.result()
                    report = json.loads((run.path / "agent.json").read_text(encoding="utf-8"))
                    report["telemetry"] = summarize(run.path, final=True)
                    save_json(run.path / "agent.json", report)
                except Exception as exc:
                    info.setdefault("activity_error", {})[name] = problem(exc)
                    progress("Ошибка статистики ботов", name, problem(exc), flush=True)
                info["runs"][name] = dict(state=state, shutdown=run.info.get("shutdown"), finished=utc())
                info["active"] = None
                save_json(path / "agent.json", info)
                if state != "completed" or run.info.get("shutdown") != "stopped" or not run.info.get("final_world"):
                    break
        valid = compare(path, info)
        cleanup = not args.keep_worlds and not info.get("activity_error") and all(
            r["shutdown"] == "stopped" and r["final_world"] and r.get("telemetry", {}).get("healthy")
            for r in info["runs"].values())
        return valid
    finally:
        if cleanup and directory.resolve().parent == BUILDS.parent.resolve() and directory.name.startswith("worlds-"):
            shutil.rmtree(directory)
        else:
            print("Сохранены временные данные для диагностики:", directory)
        if info["state"] in ("running", "preparing"):
            info.update(state="incomplete", active=None, finished=utc())
            save_json(path / "agent.json", info)
        if (path / "bots.html").exists():
            try:
                render_saved(path)
            except (OSError, ValueError):
                progress("Не удалось обновить страницу bots.html. Сводки доступны в JSON.")


def recover(path):
    """Rebuild summaries independently, even if one of the two processes never started."""
    data = {"recovered_at": utc(), "runs": {}}
    for label in ("development", "main"):
        db = path / label / "metrics.sqlite"
        if not db.is_file():
            data["runs"][label] = {"error": "No database"}
            continue
        try:
            recording = Recording(db, existing=True)
            with closing(recording.db):
                check = recording.db.execute("PRAGMA integrity_check").fetchone()[0]
                if check != "ok":
                    raise RuntimeError("SQLite integrity check failed")
                summary = recording.summary()
                summary["integrity"] = check
                data["runs"][label] = summary
            if (db.parent / "events.jsonl").exists():
                try:
                    summary["telemetry"] = summarize(db.parent, final=True)
                except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
                    summary["telemetry_error"] = problem(exc)
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            data["runs"][label] = {"error": problem(exc)}
    if not any("samples" in r for r in data["runs"].values()):
        raise RuntimeError("No readable recording in this folder")
    save_json(path / "recovered.json", data)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=7200, help="measurement seconds per build (default 7200)")
    parser.add_argument("--interval", type=int, default=5)
    parser.add_argument("--market-pvp", action="store_true", help="use normal PvP market purchases instead of the common Merlin")
    parser.add_argument("--check", action="store_true", help="validate builds and seed without launching servers")
    parser.add_argument("--keep-worlds", action="store_true", help="retain isolated saves for verification")
    parser.add_argument("--recover", type=Path, help="rebuild summaries in the specified run folder without starting Eden")
    args = parser.parse_args()
    if args.recover:
        result = recover(args.recover)
        print(args.recover / "recovered.json", {k: v.get("samples", v.get("error")) for k, v in result["runs"].items()})
        return int(any("error" in r or "telemetry_error" in r for r in result["runs"].values()))
    if not 3 <= args.interval <= 60 or args.seconds < args.interval:
        parser.error("Use an interval of 3-60 seconds and a duration of at least one interval")
    builds = preflight()
    if args.check:
        with tempfile.TemporaryDirectory() as temp:
            for name in builds:
                Instance(name, Path(temp), builds[name]).check_ports()
        print(f"Main + fit -> tasadar/development, {args.seconds} s each, {args.seconds*2} s total")
        print("PvP: market" if args.market_pvp else f"PvP: {len(fleet_roster().splitlines())} assigned, Merlin (603)")
        print({k: builds[k]["sha"] for k in ORDER}, inputs()[1])
        return 0
    path = BASE / time.strftime("%Y%m%d-%H%M%S")
    path.mkdir(parents=True)
    print("Отчёт:", path, f"\nMain + fit → tasadar/development, по {args.seconds} с. Оставьте это окно открытым.", flush=True)
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    # Keep Windows awake during an unattended run, leaving display sleep unchanged.
    kernel = ct.windll.kernel32
    if not kernel.SetThreadExecutionState(0x80000001):
        raise RuntimeError("Cannot request unattended operation")
    try:
        valid = pair(path, args, builds)
    finally:
        kernel.SetThreadExecutionState(0x80000000)
    print("Готово" if valid else "Проверьте отчёт", path / "agent.json")
    return int(not valid)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        sys.exit(problem(error))
