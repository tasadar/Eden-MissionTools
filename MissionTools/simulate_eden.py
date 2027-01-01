"""Run one isolated Eden world for a duration measured in game time."""
import argparse
import ctypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

import industry_report
import industry_decisions
from local_eden import ROOT, test_env

SERVER = ROOT / "Server"
ART = SERVER / "artifacts"
RUNS = ART / "world-runs"
SEED = ART / "compare-eden-5h" / "seed-5000"
DOTNET = ROOT / "dotnet/dotnet.exe"
PROBES = Path(__file__).with_name("industry_probes.py")
PROGRESS = re.compile(
    r"Simulation (\S+)/\S+, (\d+) actions, (\d+) due, (\d+) failures, "
    r"(\d+) timer callbacks, ([\d.,]+)x\."
)


def tool(name, *args):
    return subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         ROOT / "MissionTools" / (name + ".ps1"), *args], cwd=ROOT, text=True).strip()


def head(tree):
    return tool("Local", "git", str(tree), "rev-parse", "HEAD")


def prepare_server(task, run, probe_sha=None):
    sha = head("Server")
    cache = RUNS / "builds" / (f"{sha}-industry-{probe_sha[:16]}" if probe_sha else sha)
    if not task and (cache / "Eden.Server.dll").is_file():
        return cache, sha
    name = task or "sim-build-" + uuid.uuid4().hex[:12]
    tree = Path(tool("Worktree", "Path" if task else "Acquire", "-Task", name)).resolve(strict=True)
    try:
        revision = head(tree)
        if not task and revision != sha:
            raise RuntimeError("Development changed during build selection. Start again.")
        if not (tree / "src/Eden.Server/WorldSimulation.cs").is_file():
            raise RuntimeError("This checkout does not support --simulate-for.")
        print(f"Building {tree.name} at {revision[:12]}...", flush=True)
        artifacts = tree / "artifacts" / ("industry-run-build" if probe_sha else "world-run-build")
        env = test_env(ROOT, artifacts, artifacts / "tmp")
        with (run / "build.log").open("wb") as stream:
            flags = []
            if probe_sha:
                subprocess.run([sys.executable, "-B", "-X", "utf8", PROBES], cwd=tree, env=env,
                               stdout=stream, stderr=subprocess.STDOUT, check=True)
                targets = tree / "artifacts/telemetry/Industry.targets"
                if not targets.is_file() or hashlib.sha256(PROBES.read_bytes()).hexdigest() != probe_sha:
                    raise RuntimeError("Missing or changed industrial diagnostics during generation.")
                flags.append(f"-p:CustomAfterMicrosoftCommonTargets={targets}")
            subprocess.run([DOTNET, "build", "src/Eden.Server/Eden.Server.csproj",
                            "-c", "Release", "--artifacts-path", artifacts, "-p:RunAnalyzers=false", *flags],
                           cwd=tree, env=env, stdout=stream, stderr=subprocess.STDOUT, check=True)
        built = artifacts / "bin/Eden.Server/release"
        if "--simulate-for".encode("utf-16le") not in (built / "Eden.Server.dll").read_bytes():
            raise RuntimeError("The output does not contain the simulation command.")
        destination = run / "build" if task else cache
        staging = run / "staging"
        shutil.copytree(built, staging)
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging.rename(destination)
        return destination, revision
    finally:
        if not task:
            tool("Worktree", "Release", "-Task", name)


def run_simulation(options, seconds):
    run = RUNS / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run.mkdir(parents=True)
    print("Output:", run, flush=True)
    world = run / "world.sqlite"
    source = SEED / world.name
    catalog = ROOT / "Data/catalog.sqlite"
    if not source.is_file() or not catalog.is_file():
        raise FileNotFoundError("Expected the frozen 5000-pilot seed and the local catalog.")
    if shutil.disk_usage(run).free < 6 * 1024**3:
        raise RuntimeError("Less than 6 GiB free on the simulation volume.")
    probe_sha = hashlib.sha256(PROBES.read_bytes()).hexdigest() if options.industry_log else None
    build, revision = prepare_server(options.task, run, probe_sha)
    dll = build / "Eden.Server.dll"
    if "--simulate-for".encode("utf-16le") not in dll.read_bytes():
        raise RuntimeError("Incompatible server binary.")
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, s = divmod(rest, 60)
    duration = f"{days}.{hours:02}:{minutes:02}:{s:02}"
    manifest = dict(status="preparing", catalog=str(catalog), requested_s=seconds, duration=duration, task=options.task,
                    source=str(source), revision=revision, assembly_sha256=hashlib.sha256(dll.read_bytes()).hexdigest())
    command = [DOTNET, dll, "--simulate-for", duration, "--world", world]
    journal = run / "industry-events.jsonl"
    if probe_sha:
        manifest.update(industry_journal=journal.name, industry_probe_sha256=probe_sha,
                        world_sha256=hashlib.sha256((build / "Eden.World.dll").read_bytes()).hexdigest())
    def save(status):
        manifest["status"] = status
        temp = run / "run.tmp"
        temp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        temp.replace(run / "run.json")
    save("preparing")
    try:
        if (SEED / "world.sqlite-wal").exists() or (SEED / "world.sqlite-journal").exists():
            raise RuntimeError("The simulation source must be a closed snapshot.")
        for path in (source, SEED / "world.sqlite.mods.sqlite", catalog):
            shutil.copy2(path, run / path.name)
        env = dict(os.environ, DOTNET_ROOT=str(DOTNET.parent), DOTNET_ROOT_X64=str(DOTNET.parent))
        env.pop("EDEN_INDUSTRY_LOG", None)
        if probe_sha:
            env["EDEN_INDUSTRY_LOG"] = str(journal)
        print(f"Running {duration} of game time. Ctrl+C requests a clean stop.", flush=True)
        save("running")
        begin = time.monotonic()
        complete = False
        errors = 0
        interrupted = False
        def stop(signum, frame):
            nonlocal interrupted
            interrupted = True
            print("Waiting for the server to save...", flush=True)
        previous = signal.signal(signal.SIGINT, stop)
        try:
            with (run / "server.log").open("w", encoding="utf-8") as log:
                with subprocess.Popen(command,
                                      cwd=run, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, encoding="utf-8", errors="replace") as process:
                    for line in process.stdout:
                        log.write(line)
                        log.flush()
                        if line.startswith("Simulation ") or "[ERROR]" in line:
                            print(line.rstrip(), flush=True)
                        progress = PROGRESS.match(line)
                        if progress:
                            elapsed, actions, due, failures, callbacks, rate = progress.groups()
                            manifest.update(elapsed=elapsed, actions=int(actions), due=int(due),
                                            failures=int(failures), timer_callbacks=int(callbacks),
                                            speed=float(rate.replace(",", ".")))
                            save("running")
                        complete |= line.startswith("Simulation saved at ")
                        errors += "[ERROR]" in line
                    code = process.wait()
        finally:
            signal.signal(signal.SIGINT, previous)
        manifest.update(process_s=round(time.monotonic()-begin, 3), exit_code=code, errors=errors)
        if code != 0 or not complete or interrupted:
            save("interrupted" if interrupted else "incomplete")
            raise RuntimeError("Run incomplete. See " + str(run / "server.log"))
        result = industry_report.collect(world, run / catalog.name, source)
        context = result["context"]
        ticks = context["elapsed_ticks"] - context["baseline_ticks"]
        manifest.update(saved_ticks=ticks, totals=result["totals"])
        if ticks != seconds * 10_000_000:
            raise RuntimeError("Saved world time does not match the requested duration.")
        if probe_sha:
            with industry_report.snapshot(run / catalog.name) as definitions:
                trace = industry_decisions.summarize(journal, definitions)
            result["decisions"] = trace
            manifest["industry_trace"] = trace["summary"]
        industry_report.save_json(run / "industry.json", result)
        report = run / "industry.html"
        report.write_text(industry_report.render(result), encoding="utf-8")
        review = (errors or manifest.get("due", 1) or manifest.get("failures", 1)
                  or (probe_sha and not trace["summary"]["complete"]))
        save("review" if review else "complete")
        print("Industry:", report, flush=True)
        if review:
            raise RuntimeError("Review server.log and run.json for errors, pending actions or incomplete telemetry.")
    except BaseException:
        if manifest["status"] in ("running", "preparing"):
            save("incomplete")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    periods = parser.add_mutually_exclusive_group(required=True)
    for unit in ("days","hours","minutes","seconds"):
        periods.add_argument("--"+unit, type=int, default=0)
    parser.add_argument("--task", help="Build this active Server checkout with its current changes")
    parser.add_argument("--no-industry-log", dest="industry_log", action="store_false",
                        help="Use the original build without recording production decisions")
    options = parser.parse_args()
    seconds = options.seconds + 60 * options.minutes + 3600 * options.hours + 86400 * options.days
    if seconds <= 0:
        parser.error("Choose a positive duration.")
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    try:
        run_simulation(options, seconds)
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
