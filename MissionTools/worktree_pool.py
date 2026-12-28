"""Exclusive local Server checkouts. Git branches identify active tasks."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if (ROOT.parent / "Start-Eden.cmd").is_file() and not (ROOT / "Start-Eden.cmd").is_file():
    ROOT = ROOT.parent
BASE = "tasadar/development"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-c", "safe.directory=" + repo.as_posix(), "-C", repo, *args],
        text=True, encoding="utf-8").strip()


@contextlib.contextmanager
def locked(directory):
    # File locks are released by the OS even when the CLI is interrupted.
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "pool.lock").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def write(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temp.replace(path)


def clean(tree):
    status = git(tree, "status", "--porcelain", "--untracked-files=normal", "--ignored=matching")
    return all(line == "!! artifacts/" for line in status.splitlines())


def compatible(repo, before, after):
    # Existing C# inputs are tracked by MSBuild. Changes to other inputs,
    # including removed files and project layout, require a fresh output.
    if before == after:
        return True
    changes = git(repo, "diff", "--no-renames", "--name-status", before, after, "--")
    return all(line.startswith("M\t") and line.endswith(".cs") for line in changes.splitlines())


def checked_child(parent, name):
    child = parent / name
    check(child.resolve() == child.absolute(), f"Unexpected link: {child}")
    return child


class Pool:
    def __init__(self, root=ROOT):
        self.repo = root / "Server"
        self.trees = root / "Worktrees/Server"
        self.registry = root / "Worktrees/.server-pool"

    def slots(self):
        for path in sorted(self.registry.glob("eden-pool-*.json")):
            check(re.fullmatch(r"eden-pool-\d+", path.stem), "Invalid slot name")
            yield path, checked_child(self.trees, path.stem), json.loads(path.read_text(encoding="utf-8"))

    def lookup(self, task):
        check(task and re.fullmatch(r"[a-zA-Z0-9_-]+", task) and
              not task.lower().startswith("eden-pool-"), "Invalid task name")
        for slot in self.slots():
            if slot[2]["task"] == task:
                return slot
        return None

    def path(self, task):
        slot = self.lookup(task)
        return slot[1] if slot else self.trees / task  # Legacy task worktrees.

    def verify(self, tree, branch):
        check((tree / ".git").is_file() and
              Path(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")) == self.repo / ".git",
              f"Unregistered checkout: {tree}")
        check(git(tree, "branch", "--show-current") == branch, f"Unexpected branch: {tree}")
        check(clean(tree), f"Dirty or ignored files outside artifacts: {tree}")
        directory = Path(git(tree, "rev-parse", "--absolute-git-dir"))
        for item in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer", "locked"):
            check(not (directory / item).exists(), f"Git operation or lock: {tree}")

    def acquire(self, task):
        with locked(self.registry):
            check(not self.lookup(task) and not (self.trees / task).exists(), "Task already active")
            check(git(self.repo, "branch", "--show-current") == BASE, f"Expected Server on {BASE}")
            branch = "task/" + task
            check(not git(self.repo, "branch", "--list", "--ignore-case", branch), "Choose a new task name")
            base = git(self.repo, "rev-parse", "refs/heads/" + BASE)
            available = []
            for path, tree, state in self.slots():
                if state["task"] is not None:
                    continue
                try:
                    self.verify(tree, "")
                    check(git(tree, "rev-parse", "HEAD") == state["head"], "Slot HEAD changed")
                    data = checked_child(tree, "artifacts")
                    feature = checked_child(data, "feature-tests")
                    if data.exists():
                        check(all(p == feature for p in data.iterdir()), "Unexpected files in idle slot")
                    if feature.exists():
                        check(all(p.name in ("bin", "obj") and p.resolve() == p.absolute()
                                  for p in feature.iterdir()), "Unexpected feature outputs")
                    warm = compatible(self.repo, state["head"], base)
                except (ValueError, subprocess.CalledProcessError) as error:
                    print(f"Skipping {tree.name}: {error}", file=sys.stderr)
                    continue
                available.append((path, tree, warm))
                if warm:
                    break
            if available:
                path, tree, warm = available[-1]
                if not warm and (tree / "artifacts/feature-tests").exists():
                    # Preserve incompatible output outside the checkout for inspection.
                    import tempfile
                    archive = self.repo / "artifacts/pool-retired"
                    archive.mkdir(parents=True, exist_ok=True)
                    retired = Path(tempfile.mkdtemp(dir=archive, prefix=tree.name + "-"))
                    self.park(tree / "artifacts", retired, False)
                git(tree, "switch", "-q", "--no-overwrite-ignore", "-c", branch, base)
            else:
                index = 1
                while True:
                    name = f"eden-pool-{index:02}"
                    tree = checked_child(self.trees, name)
                    path = self.registry / (name + ".json")
                    if not tree.exists() and not path.exists():
                        break
                    index += 1
                git(self.repo, "worktree", "add", "-q", "-b", branch, str(tree), base)
            write(path, dict(task=task, head=base))
            return tree, base

    def release(self, task):
        with locked(self.registry):
            slot = self.lookup(task)
            check(slot, "No active pool task")
            path, tree, state = slot
            self.verify(tree, "task/" + task)
            head = git(tree, "rev-parse", "HEAD")
            git(self.repo, "merge-base", "--is-ancestor", head, "refs/heads/" + BASE)
            data = checked_child(tree, "artifacts")
            archive = checked_child(self.repo / "artifacts", task)
            if (data / "mission/task-state.json").exists():
                saved = archive / "mission/task-state.json"
                check(saved.exists() and saved.read_bytes() == (data / "mission/task-state.json").read_bytes(),
                      "Run Mission.ps1 Archive first")
            if data.exists():
                self.park(data, archive, compatible(self.repo, state["head"], head))
            git(tree, "switch", "-q", "--detach", head)
            write(path, dict(task=None, head=head))
            return tree

    @staticmethod
    def park(data, archive, reuse):
        # Never delete evidence. Only the standard feature build survives in the slot.
        feature = checked_child(data, "feature-tests")
        entries = [p for p in data.iterdir() if p != feature or not reuse]
        if reuse and feature.is_dir():
            entries.extend(p for p in feature.iterdir() if p.name not in ("bin", "obj"))
        for entry in entries:
            checked_child(entry.parent, entry.name)
            dest = archive / "worktree" / entry.relative_to(data)
            check(not dest.exists() and dest.resolve() == dest.absolute(), f"Archive conflict: {dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            entry.rename(dest)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["acquire", "release", "path", "list"])
    parser.add_argument("task", nargs="?")
    args = parser.parse_args()
    pool = Pool()
    if args.action == "list":
        for _, tree, data in pool.slots():
            print(tree, data["task"] or "free", data["head"][:12])
    elif args.action == "acquire":
        print(pool.acquire(args.task)[0])
    elif args.action == "release":
        print(pool.release(args.task))
    else:
        tree = pool.path(args.task)
        check(tree.exists(), "No active task")
        print(tree)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
