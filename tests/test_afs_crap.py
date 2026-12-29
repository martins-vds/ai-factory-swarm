"""tools/afs-crap: the C# CRAP gate measures the files the branch changed, not only uncommitted ones (M7)."""
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools/afs-crap"
sys.path.insert(0, str(ROOT / "tools"))
import validate  # noqa: E402

# Records each call and exits 2 (over the threshold) for a file whose name says so.
FAKE = textwrap.dedent("""\
    #!/bin/sh
    echo "$*" >> "$CRAP_CALLS"
    mkdir -p coverage/run && echo x > coverage/run/coverage.cobertura.xml
    case "$*" in *Over.cs*) exit 2;; *Broken.cs*) exit 1;; esac
    exit 0
    """)


class AfsCrapTest(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._d.name)
        bin_ = self.root / "_bin"
        bin_.mkdir()
        (bin_ / "crap4csharp").write_text(FAKE)
        (bin_ / "crap4csharp").chmod(0o755)
        self.calls = self.root / "_calls"
        self.env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "CRAP_CALLS": str(self.calls),
                    "AFS_BASE": "main"}
        self.write({"src/App/App.csproj": "<Project/>\n", "src/App/Book.cs": "class Book {}\n",
                    "src/Lib/Lib.csproj": "<Project/>\n", "src/Lib/Util.cs": "class Util {}\n",
                    ".migration/profile.yaml": "thresholds:\n  crap_max_per_method: 30\n",
                    ".gitignore": "_bin/\n_calls\n"})
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.git("checkout", "-q", "-b", "work")

    def tearDown(self):
        self._d.cleanup()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def write(self, files):
        for name, text in files.items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    def run_tool(self, *args):
        r = subprocess.run([sys.executable, str(TOOL), *args], cwd=self.root, env=self.env,
                           capture_output=True, text=True)
        calls = self.calls.read_text().splitlines() if self.calls.exists() else []
        return r.returncode, r.stdout, calls

    def test_committed_changes_are_measured_one_run_per_project(self):
        self.write({"src/App/Book.cs": "class Book { int X; }\n", "src/Lib/Util.cs": "class Util { int Y; }\n",
                    "src/App/obj/Gen.cs": "class G {}\n", "tests/T/BookTests.cs": "class T {}\n"})
        self.git("add", "-A", "-f")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "work")   # a clean tree, as in CI
        code, out, calls = self.run_tool()
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, ["src/App/Book.cs --crap-threshold 30", "src/Lib/Util.cs --crap-threshold 30"])
        self.assertIn("AFS-RESULT gate=crap verdict=pass projects=2 files=2 over=0 errors=0 threshold=30 base=main", out)

    def test_the_coverage_folder_crap4csharp_leaves_is_removed_unless_it_was_there(self):
        # M7 adopt run 52576549728: an untracked coverage/ failed acceptance's clean-inputs check
        self.write({"src/App/Book.cs": "class Book { int X; }\n"})
        code, out, calls = self.run_tool()
        self.assertEqual(code, 0, out)
        self.assertTrue(calls)
        self.assertFalse((self.root / "coverage").exists())
        self.write({"coverage/mine.txt": "keep\n"})
        self.run_tool()
        self.assertTrue((self.root / "coverage/mine.txt").exists(), "a coverage/ that was there is left alone")

    def test_a_renamed_and_edited_file_is_measured(self):
        self.git("mv", "src/App/Book.cs", "src/App/Volume.cs")
        self.write({"src/App/Volume.cs": "class Volume { int X; }\n"})
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "rename")
        code, out, calls = self.run_tool()
        self.assertEqual((code, calls), (0, ["src/App/Volume.cs --crap-threshold 30"]))

    def test_uncommitted_and_untracked_files_count_too(self):
        self.write({"src/App/New.cs": "class New {}\n"})
        code, out, calls = self.run_tool()
        self.assertEqual((code, calls), (0, ["src/App/New.cs --crap-threshold 30"]))

    def test_all_measures_every_project_even_with_nothing_changed(self):
        code, out, calls = self.run_tool("--all")
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, ["src/App/Book.cs --crap-threshold 30", "src/Lib/Util.cs --crap-threshold 30"])
        self.assertIn("base=all", out)
        self.calls.unlink()
        self.env["AFS_CRAP_SCOPE"] = "all"
        code, out, calls = self.run_tool()
        self.assertEqual(len(calls), 2)

    def test_no_changed_csharp_is_a_named_pass_without_a_run(self):
        self.write({"README.md": "x\n"})
        code, out, calls = self.run_tool()
        self.assertEqual((code, calls), (0, []))
        self.assertIn("verdict=pass reason=no-csharp-changed base=main", out)

    def test_a_method_over_the_threshold_or_a_crap4csharp_error_fails(self):
        self.write({"src/App/Over.cs": "class O {}\n"})
        code, out, _ = self.run_tool("--threshold", "8")
        self.assertEqual(code, 1)
        self.assertIn("verdict=fail projects=1 files=1 over=1 errors=0 threshold=8.0", out)
        (self.root / "src/App/Over.cs").unlink()
        self.write({"src/Lib/Broken.cs": "class B {}\n"})
        code, out, _ = self.run_tool()
        self.assertEqual(code, 1)
        self.assertIn("verdict=error", out)

    def test_without_crap4csharp_it_fails_rather_than_passing(self):
        self.write({"src/App/New.cs": "class New {}\n"})
        self.env["PATH"] = "/usr/bin:/bin"
        code, out, _ = self.run_tool()
        self.assertEqual(code, 1)
        self.assertIn("reason=no-crap4csharp", out)


class ProfileCheckTest(unittest.TestCase):
    def test_crap4csharp_changed_in_the_profile_is_refused(self):
        errors = []
        validate.check_crap_changed("profile.yaml", {"gates": {"crap": ["crap4csharp --changed --crap-threshold 30"]}},
                                    errors)
        self.assertEqual(len(errors), 1)
        self.assertIn("sees only uncommitted files", errors[0])
        errors = []
        validate.check_crap_changed("profile.yaml", {"gates": {"crap": ["python .migration/harness/tools/afs-crap",
                                                                         "crap4csharp src/App --crap-threshold 30"]}},
                                    errors)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
