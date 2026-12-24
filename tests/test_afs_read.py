"""afs-read, the file-read gate (ADR-0109): the pinned .source/ checkout, by line range, nothing outside it."""
import contextlib
import importlib.machinery
import importlib.util
import io
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("afs_read", str(ROOT / "tools/afs-read"))
ar = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_read", loader))
loader.exec_module(ar)


class FileReadGate(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        src = self.root / ".source/app/Controllers"
        src.mkdir(parents=True)
        (src / "BooksController.cs").write_text("\n".join(f"line {n}" for n in range(1, 301)) + "\n")
        (self.root / ".source/app/obj").mkdir()
        (self.root / ".source/app/obj/x.cs").write_text("line 7 generated\n")
        git = ["git", "-C", str(self.root / ".source")]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@e", "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "s"], check=True)
        self.sha = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        (self.root / ".migration").mkdir()
        (self.root / ".migration/source.lock").write_text(f"repo: o/legacy\nsha: {self.sha}\npath: app\n")

    def run_r(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = ar.main([*args, "--root", str(self.root)])
        return code, out.getvalue()

    def test_a_range_is_numbered_and_the_pin_is_printed(self):
        code, out = self.run_r(".source/app/Controllers/BooksController.cs", "--lines", "10-12")
        self.assertEqual(code, 0)
        self.assertIn(f"# .source @ {self.sha[:12]}", out)
        self.assertIn("lines 10-12 of 300", out)
        self.assertIn("   11  line 11", out)
        self.assertNotIn("Source not at its pin", out)

    def test_a_long_file_without_a_range_is_cut_and_says_so(self):
        _, out = self.run_r("app/Controllers/BooksController.cs")
        self.assertIn("lines 1-200 of 300", out)
        self.assertIn("100 more lines: read the range you need with --lines", out)

    def test_grep_locates_lines_and_skips_build_output(self):
        code, out = self.run_r("--grep", r"^line 7$")
        self.assertEqual(code, 0)
        self.assertIn("app/Controllers/BooksController.cs:7: line 7", out)
        self.assertNotIn("obj/", out)

    def test_nothing_outside_the_checkout(self):
        (self.root / "secret.txt").write_text("x")
        with self.assertRaises(SystemExit) as e:
            self.run_r("../secret.txt")
        self.assertIn("outside .source/", str(e.exception))

    def test_a_checkout_off_its_pin_warns(self):
        (self.root / ".migration/source.lock").write_text("repo: o/legacy\nsha: " + "0" * 40 + "\n")
        _, out = self.run_r("app/Controllers/BooksController.cs", "--lines", "1")
        self.assertIn("::warning title=Source not at its pin::", out)


if __name__ == "__main__":
    unittest.main()
