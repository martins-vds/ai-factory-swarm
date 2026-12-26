"""afs-worktree: an in-session Auditor's dedicated worktree gets the pinned source (M7 stand-in run 65)."""
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "afs-worktree"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class WorktreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.src = self.tmp / "legacy"
        self.src.mkdir()
        git(self.src, "init", "-q")
        (self.src / "App.java").write_text("class App {}")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-qm", "legacy")
        self.sha = git(self.src, "rev-parse", "HEAD")
        self.repo = self.tmp / "target"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / ".migration").mkdir()
        (self.repo / ".migration/source.lock").write_text(f"repo: acme/legacy\nsha: {self.sha}\n")
        (self.repo / ".gitignore").write_text(".source/\n/.source\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "target")
        subprocess.run(["git", "clone", "-q", str(self.src), str(self.repo / ".source")], check=True)
        self.commit = git(self.repo, "rev-parse", "HEAD")

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(TOOL), *args], cwd=self.repo, capture_output=True, text=True)

    def test_the_worktree_gets_the_pinned_source_and_stays_clean(self):
        wt = self.tmp / "audit"
        r = self.run_tool("add", str(wt), "--commit", self.commit)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((wt / ".source/App.java").is_file())
        self.assertEqual(git(wt, "status", "--porcelain"), "", "the link is ignored")
        self.assertEqual(self.run_tool("remove", str(wt)).returncode, 0)
        self.assertFalse(wt.exists())

    def test_a_source_at_another_sha_is_refused(self):
        (self.src / "App.java").write_text("class App { int x; }")
        git(self.src, "commit", "-qam", "moved")
        git(self.repo / ".source", "pull", "-q")
        r = self.run_tool("add", str(self.tmp / "audit2"), "--commit", self.commit)
        self.assertEqual(r.returncode, 1)
        self.assertIn("source.lock pins", r.stderr)

    def test_an_unignored_link_is_refused(self):
        (self.repo / ".gitignore").write_text(".source/\n")       # a pin from before #410
        git(self.repo, "commit", "-qam", "old ignore")
        r = self.run_tool("add", str(self.tmp / "audit3"), "--commit", git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("isn't ignored", r.stderr)
        self.assertFalse((self.tmp / "audit3").exists(), "the refused worktree is removed (WSL review)")
