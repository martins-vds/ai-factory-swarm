"""Every local session's cost record reaches main, whatever happens to its PR (ADR-0082 amendment)."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


def load(name, mod):
    loader = importlib.machinery.SourceFileLoader(mod, str(ROOT / "tools" / name))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader(mod, loader))
    loader.exec_module(m)
    return m


aw = load("afs-worker", "afs_worker_costs")
costs = load("afs-costs", "afs_costs_collect")

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, **ENV}).stdout.strip()


class CostBranches(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.remote = self.tmp / "remote.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = self.tmp / "seed"
        git(self.tmp, "clone", "-q", str(self.remote), str(seed))
        (seed / ".migration/costs").mkdir(parents=True)
        (seed / ".migration/costs/old.json").write_text("{}\n")
        (seed / "README.md").write_text("x\n")
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "init")
        git(seed, "push", "-q", "origin", "HEAD:main")
        self.ws = self.tmp / "ws"
        git(self.tmp, "clone", "-q", str(self.remote), str(self.ws))
        git(self.ws, "checkout", "-q", "-b", "local/LI-X")

    def session_record(self, sid, credits):
        (self.ws / f".migration/costs/{sid}.json").write_text(json.dumps({"session_id": sid,
                                                                            "copilot_summary": {"ai_credits": credits}}))

    def test_a_handed_off_sessions_record_reaches_main_through_the_costs_workflow(self):
        self.session_record("abc123", 7.73)
        self.assertEqual(aw.push_cost_records(self.ws), "pushed afs/costs/abc123")
        self.assertEqual(git(self.ws, "status", "--porcelain"), "?? .migration/costs/abc123.json",
                         "the session's checkout and index are untouched")
        files = git(self.tmp, "--git-dir", str(self.remote), "diff-tree", "--no-commit-id", "--name-only", "-r",
                    "afs/costs/abc123^", "afs/costs/abc123")
        self.assertEqual(files, ".migration/costs/abc123.json", "one commit on main adding only the record")
        self.assertEqual(git(self.tmp, "--git-dir", str(self.remote), "rev-parse", "afs/costs/abc123^"),
                         git(self.tmp, "--git-dir", str(self.remote), "rev-parse", "main"))

        # the costs workflow on main: collect brings it in...
        ci = self.tmp / "ci"
        git(self.tmp, "clone", "-q", str(self.remote), str(ci))
        cwd = os.getcwd()
        os.chdir(ci)
        try:
            self.assertEqual(costs.main(["collect", "--delete-landed"]), 0)
            self.assertEqual(json.loads((ci / ".migration/costs/abc123.json").read_text())["copilot_summary"],
                             {"ai_credits": 7.73})
            self.assertIn("afs/costs/abc123", git(ci, "ls-remote", "--heads", "origin"), "not landed yet: kept")
            # ...its PR merges; the next run deletes the branch
            git(ci, "add", "-A")
            git(ci, "commit", "-qm", "Costs")
            git(ci, "push", "-q", "origin", "HEAD:main")
            self.assertEqual(costs.main(["collect", "--delete-landed"]), 0)
            self.assertNotIn("afs/costs/abc123", git(ci, "ls-remote", "--heads", "origin"))
        finally:
            os.chdir(cwd)

    def test_a_record_already_on_main_is_not_pushed_again(self):
        (self.ws / ".migration/costs/old.json").write_text("{}\n")
        self.assertEqual(aw.push_cost_records(self.ws), "no session record to push")

    def test_the_session_pushes_its_records_and_the_workflow_collects_them(self):
        self.assertIn("push_cost_records(ws)", (ROOT / "tools/afs-worker").read_text())
        self.assertIn("afs-costs collect --delete-landed", (ROOT / "templates/target/afs-costs.yml").read_text())


if __name__ == "__main__":
    unittest.main()
