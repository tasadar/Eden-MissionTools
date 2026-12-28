"""Verify contribution tracking with local Git and simulated PR responses."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from contribution import BASE, FORK, ROOT, UPSTREAM, blocker, git, group, link, read_pr, reconcile, refresh


class ContributionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "Server"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.name", "Local Test")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "commit.gpgsign", "false")
        base = self.commit("Initial")
        git(self.repo, "switch", "-qc", BASE)
        self.data = dict(base=base, through=base, nextId=1, items=[])

    def commit(self, title):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", title)
        return git(self.repo, "rev-parse", "HEAD")

    def test_merge_hook_replays_missed_changes_exactly_once(self):
        tools = self.root / "MissionTools"
        tools.mkdir()
        for name in ("worktree_pool.py", "contribution.py", "Contribution.ps1"):
            shutil.copy(ROOT / "MissionTools" / name, tools)
        script = self.root / "Merge-EdenTask.ps1"
        shutil.copy(ROOT / script.name, script)
        path = tools / "Contributions.json"
        path.write_text(json.dumps(self.data), encoding="utf-8")
        first = self.commit("Previously integrated")
        git(self.repo, "switch", "-qc", "task/second")
        second = self.commit("Second")
        git(self.repo, "switch", "-q", BASE)
        result = subprocess.run(["pwsh", "-NoProfile", "-File", script, "-Component", "Server", "-Commit", second],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = path.read_bytes()
        self.assertEqual([i["commits"] for i in json.loads(saved)["items"]], [[first], [second]], result.stdout)
        subprocess.run(["pwsh", "-NoProfile", "-File", tools / "Contribution.ps1", "Update"], check=True)
        self.assertEqual(path.read_bytes(), saved)

    def test_no_skipping_and_upstream_merge(self):
        self.commit("Feature")
        self.commit("Next feature")
        reconcile(self.repo, self.data)
        info = dict(number=70, branch="feature/one", status="open", head=self.data["items"][0]["commits"][0])
        with self.assertRaises(ValueError):
            link(self.repo, self.data, 2, info)
        link(self.repo, self.data, 1, info)
        refresh(self.data, {(70, "feature/one"): dict(info, status="closed")})
        self.assertIn("closed", blocker(self.data))
        with self.assertRaises(ValueError):
            link(self.repo, self.data, 2, dict(info, number=71))
        git(self.repo, "switch", "-q", "main")
        merged = self.commit("Squashed feature")
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.commit("Upstream work"))
        git(self.repo, "switch", "-q", BASE)
        refresh(self.data, {(70, "feature/one"): dict(info, status="merged", merge=merged)})
        self.assertIsNone(blocker(self.data))
        git(self.repo, "merge", "--no-ff", "-qm", "Sync upstream", "origin/main")
        self.assertEqual(reconcile(self.repo, self.data), [])
        self.assertIsNone(blocker(self.data))
        link(self.repo, self.data, 2, dict(info, number=71, branch="feature/two"))
        self.assertEqual(len(self.data["items"]), 2)

    def test_stack_while_predecessors_remain_open(self):
        one = self.commit("First")
        two = self.commit("Second")
        three = self.commit("Third")
        reconcile(self.repo, self.data)
        link(self.repo, self.data, 1, dict(number=70, branch="one", status="open", head=one))
        self.assertIsNone(blocker(self.data))
        with self.assertRaisesRegex(ValueError, "next"):
            link(self.repo, self.data, 3, dict(number=72, branch="three", status="open", head=three))
        with self.assertRaisesRegex(ValueError, "#70"):
            link(self.repo, self.data, 2, dict(number=71, branch="two", status="open", head=self.data["base"]))
        link(self.repo, self.data, 2, dict(number=71, branch="two", status="open", head=two))
        link(self.repo, self.data, 3, dict(number=72, branch="three", status="open", head=three))
        self.assertEqual([i["status"] for i in self.data["items"]], ["open"] * 3)

    def test_group_and_recover_review_fixes(self):
        first = self.commit("Feature")
        second = self.commit("Correction")
        reconcile(self.repo, self.data)
        group(self.data, 2, 1)
        link(self.repo, self.data, 1, dict(number=70, branch="fix/one", status="open"))
        self.commit("Another feature")
        fix = self.commit("Review feedback")
        reconcile(self.repo, self.data)
        group(self.data, 4, 1)
        self.assertEqual(reconcile(self.repo, self.data), [])
        self.assertEqual(self.data["items"][0]["commits"], [first, second, fix])
        self.assertEqual(self.data["items"][1]["id"], 3)

    def test_reject_history_loss_and_duplicate_commits(self):
        first = self.commit("Feature")
        reconcile(self.repo, self.data)
        self.data["items"][0]["commits"].append(first)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            reconcile(self.repo, self.data)
        self.data["items"][0]["commits"].pop()
        self.data["through"] = "0" * 40
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            reconcile(self.repo, self.data)
        self.data["through"] = self.data["base"]
        with self.assertRaisesRegex(ValueError, "registry"):
            reconcile(self.repo, self.data)

    def test_partial_github_update_does_not_change_queue(self):
        self.commit("First")
        self.commit("Second")
        reconcile(self.repo, self.data)
        for item in self.data["items"]:
            item.update(status="open", number=item["id"], branch=f"fix/{item['id']}")
        with self.assertRaisesRegex(ValueError, "Retry Sync"):
            refresh(self.data, {(1, "fix/1"): dict(status="merged")})
        self.assertEqual(self.data["items"][0]["status"], "open")

    def test_github_identity_and_merge_state(self):
        pr = dict(number=70, state="closed", merged=True, merge_commit_sha="3" * 40,
                  base=dict(repo=dict(full_name=UPSTREAM), ref="main"),
                  head=dict(repo=dict(full_name=FORK), ref="fix/one", sha="4" * 40))
        with patch("contribution.urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps(pr).encode())):
            self.assertEqual(read_pr(70, "fix/one")["merge"], "3" * 40)
            with self.assertRaises(ValueError):
                read_pr(70, "fix/wrong")
            pr["head"]["repo"]["full_name"] = "someone/Eden-Server"
            with self.assertRaises(ValueError):
                read_pr(70, "fix/one")


if __name__ == "__main__":
    unittest.main()
