"""Exercise the local workflow against disposable Git repositories."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import contextlib
import io
import shutil

import mission
from worktree_pool import BASE, ROOT, Pool, git


class PoolTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.pool = Pool(self.root)
        repo = self.pool.repo
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.name", "Local Test")
        git(repo, "config", "user.email", "test@example.invalid")
        git(repo, "config", "commit.gpgsign", "false")
        (repo / ".gitignore").write_text("artifacts/\n.env\n")
        (repo / "A.cs").write_text("// initial\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "Initial")
        git(repo, "switch", "-q", "-c", BASE)

    def test_isolation_and_reuse(self):
        a, head = self.pool.acquire("one")
        b, _ = self.pool.acquire("two")
        self.assertNotEqual(a, b)
        with self.assertRaises(ValueError):
            self.pool.acquire("one")
        with self.assertRaises(ValueError):
            self.pool.acquire("../one")
        feature = a / "artifacts/feature-tests"
        for folder in ("bin", "obj", "results"):
            (feature / folder).mkdir(parents=True)
            (feature / folder / "marker").touch()
        self.pool.release("one")
        self.assertEqual(self.pool.acquire("three"), (a, head))
        self.assertEqual(git(a, "branch", "--show-current"), "task/three")
        self.assertEqual(self.pool.path("two"), b)
        for folder in ("bin", "obj"):
            self.assertTrue((feature / folder / "marker").exists())
        self.assertFalse((feature / "results").exists())
        self.assertTrue((self.pool.repo / "artifacts/one/worktree/feature-tests/results/marker").exists())

    def test_reject_dirty_or_unmerged_and_integrate(self):
        tree, base = self.pool.acquire("feature")
        for name in (".env", "new.txt", "A.cs"):
            changed = tree / name
            changed.write_text("// edit\n")
            with self.assertRaises(ValueError):
                self.pool.release("feature")
            if name != "A.cs":
                changed.unlink()
        git(tree, "commit", "-qam", "Edit")
        with self.assertRaises(subprocess.CalledProcessError):
            self.pool.release("feature")
        target = self.root / "Merge-EdenTask.ps1"
        shutil.copyfile(ROOT / target.name, target)
        updated = git(tree, "rev-parse", "HEAD")
        subprocess.run(["pwsh", "-NoProfile", "-File", target, "-Component", "Server", "-Commit", updated],
                       check=True, capture_output=True)
        self.assertEqual(git(self.pool.repo, "rev-parse", BASE), updated)
        self.assertEqual(git(self.pool.repo, "rev-parse", "main"), base)
        self.pool.release("feature")
        self.assertEqual(self.pool.acquire("next"), (tree, updated))

    def test_idle_slot_sync_and_invalidation(self):
        tree, _ = self.pool.acquire("a")
        cached = tree / "artifacts/feature-tests/obj"
        cached.mkdir(parents=True)
        (cached / "marker").touch()
        self.pool.release("a")
        repo = self.pool.repo
        (repo / "A.cs").write_text("// updated\n")
        git(repo, "commit", "-qam", "New base")
        self.assertEqual(self.pool.acquire("b")[0], tree)
        self.assertEqual((tree / "A.cs").read_bytes(), (repo / "A.cs").read_bytes())
        self.assertTrue((cached / "marker").exists())
        self.pool.release("b")
        (repo / "test.proto").touch()
        git(repo, "add", "test.proto")
        git(repo, "commit", "-qm", "Change generated inputs")
        self.assertEqual(self.pool.acquire("c")[0], tree)
        self.assertFalse(cached.exists())

    def test_mission_lifecycle(self):
        samples = self.root / "Samples/sample"
        samples.mkdir(parents=True)
        (samples / "capture.json").touch()
        args = SimpleNamespace(action="new", task="example", run="sample", trx=None)
        with patch.multiple(mission, ROOT=self.root, SERVER=self.pool.repo, BASE=self.root), \
                patch.object(mission, "build", return_value={"usable": True, "missionId": 1}), \
                contextlib.redirect_stdout(io.StringIO()):
            mission.main(args)
            self.assertEqual(mission.statefile(args.task).parents[2], self.pool.path(args.task))
            with self.assertRaises(ValueError):
                self.pool.release(args.task)
            args.action = "archive"
            mission.main(args)
            self.pool.release(args.task)
            args.action = "status"
            mission.main(args)


if __name__ == "__main__":
    unittest.main()
