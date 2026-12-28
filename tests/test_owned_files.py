"""A role's files changed after its finish check passed fail the PR (ADR-0111; M7: the orchestrator edited the
Planner's plan and return on #128 after the Planner finished)."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import owned_files  # noqa: E402


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class OwnedFiles(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        git(self.d, "init", "-q", "-b", "main")
        git(self.d, "config", "user.email", "t@e"); git(self.d, "config", "user.name", "t")
        (self.d / "README.md").write_text("x")
        git(self.d, "add", "."); git(self.d, "commit", "-qm", "base")
        git(self.d, "checkout", "-q", "-b", "plan")
        self.write(".migration/plan/w.md", "plan v1")
        self.write(".migration/returns/70.afs-planner.yaml", "ticket: 70\n")
        self.record("afs-planner", "70", "2026-12-25T05:40:00Z")
        git(self.d, "add", "."); git(self.d, "commit", "-qm", "planner")

    def write(self, path, text):
        p = self.d / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def record(self, role, ticket, at, name="s1"):
        changed = [".migration/plan/w.md", f".migration/returns/{ticket}.{role}.yaml"]
        owned = owned_files.fingerprint(ticket, role, changed, root=self.d)
        p = self.d / owned_files.RECORDS / f"{name}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        runs = json.loads(p.read_text()) if p.exists() else []
        runs.append({"at": at, "role": role, "ticket": ticket, "decision": "pass", "owned": owned})
        p.write_text(json.dumps(runs))

    def test_the_planners_files_as_it_left_them_pass(self):
        self.assertEqual(owned_files.problems("main", root=self.d), [])

    def test_an_edit_after_the_planner_finished_fails_and_says_to_send_it_back(self):
        self.write(".migration/plan/w.md", "plan v2, corrected by the orchestrator")
        git(self.d, "commit", "-qam", "orchestrator edits the plan")
        out = owned_files.problems("main", root=self.d)
        self.assertEqual(len(out), 1)
        self.assertIn("`.migration/plan/w.md` changed after afs-planner's finish check passed on 70", out[0])
        self.assertIn("send it back to afs-planner", out[0])

    def test_a_later_passing_check_by_the_role_covers_its_own_change(self):
        self.write(".migration/plan/w.md", "plan v2")
        self.record("afs-planner", "70", "2026-12-25T06:00:00Z", name="s2")
        git(self.d, "add", "."); git(self.d, "commit", "-qm", "planner continuation")
        self.assertEqual(owned_files.problems("main", root=self.d), [])

    def test_a_file_no_check_recorded_makes_no_claim(self):
        self.write(".migration/plan/other.md", "x")
        git(self.d, "add", "."); git(self.d, "commit", "-qm", "unrecorded")
        self.assertEqual(owned_files.problems("main", root=self.d), [])

    def test_what_a_role_owns(self):
        self.assertTrue(owned_files.owns(".migration/spec/w/a.yaml", "95", "afs-characterizer"))
        self.assertFalse(owned_files.owns(".migration/spec/w/a.yaml", "70", "afs-program-orchestrator"))
        self.assertTrue(owned_files.owns(".migration/handoffs/70.md", "70", "afs-planner"))
        self.assertFalse(owned_files.owns(".migration/returns/70.afs-planner.yaml", "70", "afs-program-orchestrator"))


if __name__ == "__main__":
    unittest.main()


class RecordsAppendOnlyTest(unittest.TestCase):
    """M7: a session writes its own finish-check records; CI checks a PR only appends to them."""

    def setUp(self):
        import json
        import shutil
        import subprocess
        import tempfile
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)
        self.json = json
        self.git = lambda *a: subprocess.run(["git", *a], cwd=self.d, check=True, capture_output=True, text=True).stdout
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@e.x")
        self.rec = self.d / ".migration/evidence/finish-check/s1.json"
        self.rec.parent.mkdir(parents=True)
        self.entry = {"at": "1", "role": "afs-planner", "ticket": "9", "decision": "allow", "owned": {"a": "b"}}
        self.rec.write_text(json.dumps([self.entry]))
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def commit(self, entries):
        self.rec.write_text(self.json.dumps(entries))
        self.git("commit", "-qam", "change")
        return owned_files.record_problems(self.base, "HEAD", self.d)

    def test_appending_passes(self):
        self.assertEqual(self.commit([self.entry, dict(self.entry, at="2")]), [])

    def test_editing_or_dropping_an_entry_fails(self):
        self.assertIn("append-only", self.commit([dict(self.entry, owned={"a": "forged"})])[0])
        self.assertIn("append-only", self.commit([])[0])

    def test_a_new_record_file_and_garbage(self):
        other = self.d / ".migration/evidence/finish-check/s2.json"
        other.write_text(self.json.dumps([self.entry]))
        self.git("add", "-A")
        self.git("commit", "-qm", "new session")
        self.assertEqual(owned_files.record_problems(self.base, "HEAD", self.d), [])
        other.write_text("not json")
        self.git("commit", "-qam", "garbage")
        self.assertIn("isn't a JSON list", owned_files.record_problems(self.base, "HEAD", self.d)[0])
