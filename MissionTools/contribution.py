"""Local, ordered Eden contributions. Only Sync and Link read GitHub."""
import argparse
from datetime import datetime, timezone
import json
import re
import subprocess
import sys
from urllib.request import Request, urlopen

from worktree_pool import BASE, ROOT, check, git, locked, write

UPSTREAM = "Deep-Space-Simulations/Eden-Server"
FORK = "tasadar/Eden-Server"


def sha(value):
    check(re.fullmatch("[0-9a-f]{40}", value), "Expected a full Git SHA")
    return value


def ancestor(repo, commit, ref):
    return git(repo, "merge-base", sha(commit), ref) == commit


def reconcile(repo, data):
    """Replay the development spine, excluding upstream side branches."""
    items = data["items"]
    commits = [sha(c) for item in items for c in item["commits"]]
    check(len(set(commits)) == len(commits), "Duplicate contribution commit")
    ids = [item["id"] for item in items]
    check(ids == sorted(set(ids)) and data["nextId"] > max(ids, default=0), "Invalid queue IDs")
    numbers = set()
    waiting = False
    for item in items:
        check(item["commits"], "Empty contribution")
        if item["status"] == "queued":
            waiting = True
        else:
            check(not waiting and item["status"] in ("open", "closed", "merged"), "Invalid publication order")
            check(item["number"] not in numbers, "Duplicate PR number")
            numbers.add(item["number"])
    previous = sha(data["base"])
    history = git(repo, "log", "--first-parent", "--reverse", "--format=%H%x09%P%x09%s",
                  previous + "..refs/heads/" + BASE)
    covered = set()
    added = []
    replay = data["through"] == previous
    for line in history.splitlines():
        commit, parents, *subject = line.split("\t", 2)
        title = subject[0] if subject else commit[:12]
        parents = parents.split()
        check(parents[0] == previous, "Unexpected development history. Check the queue base.")
        if len(parents) == 1:
            covered.add(commit)
            if replay:
                entry = dict(id=data["nextId"], title=title, commits=[commit], status="queued")
                items.append(entry)
                added.append(entry)
                data["nextId"] += 1
        elif commit == data.get("initialIntegration"):
            # The original #50/#51 integration predates the queue. Include both sides once.
            covered.update(git(repo, "rev-list", "--no-merges", previous + ".." + commit).split())
        else:
            check(len(parents) == 2 and ancestor(repo, parents[1], "refs/remotes/origin/main"),
                  f"Unrecognized merge {commit}. Review before adding contributions.")
        previous = commit
        if commit == data["through"]:
            replay = True
    check(replay, "Queue checkpoint is no longer on development. Check history before continuing.")
    check(len(covered) == len(commits) + len(added) and covered.issuperset(commits),
          "Queue and development commits differ. Check the registry before continuing.")
    data["through"] = previous
    return added


def pending(data):
    return next((i for i in data["items"] if i["status"] == "queued"), None)


def blocker(data):
    for item in data["items"]:
        if item["status"] == "closed":
            return f"#{item['number']} was closed without merging"
    return None


def group(data, source, target):
    items = data["items"]
    check(len(items) >= 2 and items[-1]["id"] == source and items[-1]["status"] == "queued",
          "Group requires the last queued ID as source")
    into = next((i for i in items[:-1] if i["id"] == target), None)
    check(into and (into["status"] == "open" or (into == items[-2] and into["status"] == "queued")),
          "Group into the preceding queued contribution or its open PR")
    into["commits"].extend(items.pop()["commits"])


def read_pr(number, branch):
    url = f"https://api.github.com/repos/{UPSTREAM}/pulls/{number}"
    with urlopen(Request(url, headers={"User-Agent": "Eden-contribution-queue"}), timeout=15) as response:
        pr = json.load(response)
    base, head = pr["base"], pr["head"]
    check(pr["number"] == number and base["repo"]["full_name"] == UPSTREAM and base["ref"] == "main"
          and head["repo"] and head["repo"]["full_name"] == FORK and head["ref"] == branch,
          f"Unexpected owner, branch or target for #{number}")
    status = "merged" if pr["merged"] else pr["state"]
    check(status in ("merged", "open", "closed"), f"Unexpected state of #{number}")
    result = dict(number=number, branch=branch, head=sha(head["sha"]), status=status)
    if status == "merged":
        result["merge"] = sha(pr["merge_commit_sha"])
    return result


def active(data):
    return [(i["number"], i["branch"]) for i in data["items"] if i["status"] in ("open", "closed")]


def refresh(data, responses):
    check(active(data) == list(responses), "Queue changed during sync. Retry Sync.")
    for item in data["items"]:
        if item["status"] in ("open", "closed"):
            item.update(responses[item["number"], item["branch"]])
    data["checkedUtc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")


def link(repo, data, entry_id, info):
    item = pending(data)
    check(item and item["id"] == entry_id and not blocker(data),
          "Only the next unblocked contribution can be linked")
    check(all(i.get("number") != info["number"] for i in data["items"]), "PR already linked")
    for prior in data["items"]:
        if prior["status"] == "open":
            check(ancestor(repo, prior["head"], sha(info["head"])),
                  f"PR head does not include #{prior['number']}. Fetch the fork and check the series.")
    item.update(info)


def describe(item):
    pr = f"#{item['number']}" if "number" in item else "-"
    commits = " ".join(c[:7] for c in item["commits"])
    return f"{item['id']:03} {item['status']:7} {pr:5} {commits}  {item['title']}"


def show_next(repo, data):
    queued = pending(data)
    reason = blocker(data)
    opened = [i for i in data["items"] if i["status"] == "open"]
    if opened:
        print("Merge order:", " -> ".join(f"#{i['number']}" for i in opened))
        print("Series tip:", opened[-1]["branch"], opened[-1]["head"])
    merged = [i for i in data["items"] if i["status"] == "merged"]
    if merged:
        integrated = set(git(repo, "rev-list", "refs/heads/" + BASE).split())
        for item in merged:
            if sha(item["merge"]) not in integrated:
                print(f"Sync origin/main into {BASE} for #{item['number']}")
    if reason:
        print("Waiting:", reason)
    if queued:
        print("Next:", describe(queued))
        if not reason:
            print(" ".join(queued["commits"]))
    elif not reason:
        print("No unpublished contributions")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("update", "list", "next", "sync"):
        commands.add_parser(name)
    bind = commands.add_parser("link")
    bind.add_argument("--id", type=int, required=True)
    bind.add_argument("--number", type=int, required=True)
    bind.add_argument("--branch", required=True)
    combine = commands.add_parser("group")
    combine.add_argument("--id", type=int, required=True)
    combine.add_argument("--into", type=int, required=True)
    args = parser.parse_args()
    repo = ROOT / "Server"
    path = ROOT / "MissionTools/Contributions.json"

    # Never hold the local queue lock over a network call.
    if args.action == "sync":
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        responses = {key: read_pr(*key) for key in active(snapshot)}
    if args.action == "link":
        info = read_pr(args.number, args.branch)
    with locked(ROOT / "Worktrees/.contributions"):
        original = path.read_text(encoding="utf-8")
        data = json.loads(original)
        added = reconcile(repo, data)
        if args.action == "sync":
            refresh(data, responses)
        elif args.action == "link":
            link(repo, data, args.id, info)
        elif args.action == "group":
            group(data, args.id, args.into)
        if data != json.loads(original):
            write(path, data)
    if args.action == "update":
        for item in added:
            print("Queued:", describe(item))
    else:
        print("GitHub status checked:", data.get("checkedUtc", "unknown"))
        if args.action != "next":
            for item in data["items"]:
                print(describe(item))
        show_next(repo, data)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
