"""tools/afs-source-copy: a writable copy of the read-only pinned source (ADR-0090)."""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class SourceCopyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.clone = self.tmp / "clone"
        src = self.clone / ".source/legacy"
        (src / "src/main/resources").mkdir(parents=True)
        (src / "src/main/resources/seed.sql").write_text("insert ...")
        (src / "pom.xml").write_text("<project/>")
        (src / "target/classes").mkdir(parents=True)
        (src / ".git").mkdir()
        (self.clone / ".migration/harness").mkdir(parents=True)
        (self.clone / ".migration/source.lock").write_text("repo: o/r\nsha: abc\npath: legacy\n")
        (self.clone / ".migration/harness/session-setup.json").write_text(json.dumps({"source_build_outputs": ["target/"]}))
        subprocess.run(["chmod", "-R", "a-w", str(self.clone / ".source")], check=True)   # as setup leaves it
        self.addCleanup(subprocess.run, ["chmod", "-R", "u+w", str(self.clone / ".source")])

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-source-copy"), *args, "--root", str(self.clone)],
                              capture_output=True, text=True)

    def test_the_copy_is_writable_and_leaves_out_vcs_and_build_outputs(self):
        dest = self.tmp / "build/legacy"
        r = self.run_tool(str(dest))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(dest))
        self.assertEqual((dest / "pom.xml").read_text(), "<project/>")
        self.assertFalse((dest / "target").exists(), "build outputs stay behind")
        self.assertFalse((dest / ".git").exists())
        for p in (dest, dest / "src/main/resources", dest / "pom.xml", dest / "src/main/resources/seed.sql"):
            self.assertTrue(p.stat().st_mode & stat.S_IWUSR, f"{p} is writable")
        (dest / "target").mkdir()          # what the build failed to do in a plain copy
        self.assertEqual((self.clone / ".source/legacy/pom.xml").stat().st_mode & 0o222, 0, "the source stays read-only")

    def test_an_existing_destination_is_refused(self):
        dest = self.tmp / "exists"
        dest.mkdir()
        r = self.run_tool(str(dest))
        self.assertEqual(r.returncode, 1)
        self.assertIn("already exists", r.stderr)

    def test_no_pinned_source_says_so(self):
        subprocess.run(["chmod", "-R", "u+w", str(self.clone / ".source")], check=True)
        subprocess.run(["rm", "-rf", str(self.clone / ".source")], check=True)
        r = self.run_tool(str(self.tmp / "x"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("no pinned source", r.stderr)


if __name__ == "__main__":
    unittest.main()
