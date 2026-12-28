"""tools/afs-mutation: parsing, path filtering, and (when mutmut 2.x is installed) a real run."""
import importlib.machinery
import importlib.util
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import unittest.mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
loader = importlib.machinery.SourceFileLoader("afs_mutation", str(ROOT / "tools/afs-mutation"))
spec = importlib.util.spec_from_loader("afs_mutation", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)

JUNIT = """<?xml version="1.0" ?><testsuites><testsuite name="mutmut" tests="4" failures="1" errors="0" skipped="1">
<testcase name="Mutant #1" file="src/a.py" line="3"/>
<testcase name="Mutant #2" file="src/a.py" line="4"/>
<testcase name="Mutant #3" file="src/a.py" line="5"><failure message="bad survived"/></testcase>
<testcase name="Mutant #4" file="src/a.py" line="6"><skipped/></testcase>
</testsuite></testsuites>"""


class AfsMutationTest(unittest.TestCase):
    def test_fatal_mutmut_run_is_reported_not_dropped(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append((cmd, kw.get("env", {}).get("POSTGRES_DB")))
            if cmd[:2] == ["mutmut", "run"]:
                # src/a.py: mutants survived (bit 2) — fine; src/b.py: fatal (bit 1), e.g. tests fail unmutated
                rc = 2 if cmd[3] == "src/a.py" else 1
                return subprocess.CompletedProcess(cmd, rc, stdout="baseline tests failed\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="<testsuite/>", stderr="")

        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(m.subprocess, "run", fake_run):
            xml, _, failed, _ = m.run_shard(1, d, ["src/a.py", "src/b.py"], {"src/a.py": "x", "src/b.py": "y"},
                                         {"POSTGRES_DB": "cargotracker"})
        self.assertEqual([f for f, _ in failed], ["src/b.py"])
        self.assertIn("baseline tests failed", failed[0][1])
        self.assertTrue(all(db == "cargotracker_w1" for _, db in calls), calls)

    def test_profile_services_env_supplies_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "profile.yaml"
            p.write_text("services: {compose: compose.yaml, test: [db], env: {POSTGRES_DB: cargotracker}}\n")
            self.assertEqual(m.services_env(str(p)), ({"POSTGRES_DB": "cargotracker"}, True))
            p.write_text("services: {compose: compose.yaml, test: [db]}\n")
            self.assertEqual(m.services_env(str(p)), ({}, True))
            p.write_text("gates: {}\n")
            self.assertEqual(m.services_env(str(p)), ({}, False))

    def test_score_counts_failures_as_survivors_and_ignores_skipped(self):
        killed, survived, skipped, locs = m.score_from_junit(JUNIT)
        self.assertEqual((killed, survived, skipped), (2, 1, 1))
        self.assertEqual(locs, ["src/a.py:5 Mutant #3"])

    def test_survivors_are_written_for_the_ticket(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            try:
                os.chdir(d)
                with unittest.mock.patch.dict(os.environ, {"AFS_TICKET": "HR-04D"}):
                    self.assertIsNone(m.write_survivors(["src/a.py:5 Mutant #3"], 0.5, 0.8, 1, 1, "main"),
                                      "no .migration/: nothing to write")
                    os.mkdir(".migration")
                    path = m.write_survivors(["src/a.py:5 Mutant #3", "src/b.py:9 Mutant #7"], 0.5, 0.8, 2, 2, "main")
                    text = path.read_text()
                self.assertEqual(path.as_posix(), ".migration/evidence/mutants/HR-04D.md")
                self.assertIn("- `src/b.py:9 Mutant #7`", text)
                self.assertIn("score 0.500, threshold 0.8", text)
                with unittest.mock.patch.dict(os.environ, {"AFS_TICKET": "adhoc"}):
                    self.assertIsNone(m.write_survivors([], 1.0, 0.8, 1, 0, "main"), "no ticket: nothing to write")
            finally:
                os.chdir(cwd)

    def test_survivor_diffs_come_from_mutmut_show(self):
        def fake_run(cmd, **kw):
            if cmd[:2] == ["mutmut", "run"]:
                return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="")
            if cmd[:2] == ["mutmut", "junitxml"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=JUNIT, stderr="")
            if cmd[:2] == ["mutmut", "show"]:
                self.assertEqual(cmd[2], "3")
                return subprocess.CompletedProcess(cmd, 0, stdout="--- src/a.py\n+++ src/a.py\n@@ -5 +5 @@\n"
                                                   "-    return a + b\n+    return a - b\n", stderr="")
            raise AssertionError(cmd)

        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(m.subprocess, "run", fake_run):
            _, _, _, diffs = m.run_shard(0, d, ["src/a.py"], {"src/a.py": "x"}, {})
        self.assertEqual(diffs, {"src/a.py:5 Mutant #3": "@@ -5 +5 @@\n-    return a + b\n+    return a - b"})

    def test_survivor_file_shows_each_mutants_diff(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            try:
                os.chdir(d)
                os.mkdir(".migration")
                with unittest.mock.patch.dict(os.environ, {"AFS_TICKET": "DM-05C"}):
                    path = m.write_survivors(["src/a.py:5 Mutant #3", "src/a.py:9 Mutant #4"], 0.5, 0.8, 2, 2, "main",
                                             {"src/a.py:5 Mutant #3": "-    return a + b\n+    return a - b"})
                text = path.read_text()
            finally:
                os.chdir(cwd)
        self.assertIn("- `src/a.py:5 Mutant #3`\n\n  ```diff\n  -    return a + b\n  +    return a - b\n  ```", text)
        self.assertIn("- `src/a.py:9 Mutant #4`", text, "a survivor without a diff is still listed")

    def test_any_failing_test_run_is_a_kill(self):
        # mutmut 2.x kills a mutant only on exit 1: pytest's 2 (collection error), 3 and 4 must map to 1
        self.assertEqual(m.pytest_exit(0), 0)
        self.assertEqual(m.pytest_exit(1), 1)
        self.assertEqual(m.pytest_exit(2), 1)
        self.assertEqual(m.pytest_exit(3), 1)
        self.assertEqual(m.pytest_exit(4), 1)
        self.assertEqual(m.pytest_exit(5), 5, "no tests ran: the mutant was not caught")

    def test_mutant_that_breaks_an_import_is_killed(self):
        # BK-05H: `view = None` / `include('XX…XX')` in urls.py broke the import, pytest exited 2, and
        # mutmut counted all nine mutants as survivors. The narrowed runner must exit 1 instead.
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            (root / "urls.py").write_text("def view():\n    return 1\nroutes = [view]\n")
            (root / "test_urls.py").write_text("import urls\n\ndef test_routes():\n    assert urls.routes[0]() == 1\n")
            runner = " ".join(m.base_cmd() + ["test_urls.py"])
            ok = subprocess.run(runner, shell=True, cwd=t, capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            (root / "urls.py").write_text("import XXmissingXX\nroutes = []\n")      # the mutant
            broken = subprocess.run(runner, shell=True, cwd=t, capture_output=True, text=True)
            self.assertEqual(broken.returncode, 1, broken.stdout + broken.stderr)
            self.assertNotIn("AFS-TOOL", broken.stderr, "a mutant's test run is not a gate run")
            plain = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_urls.py"],
                                   cwd=t, capture_output=True, text=True)
            self.assertEqual(plain.returncode, 2, "plain pytest exits 2 here: the case mutmut misread")

    def test_default_excludes(self):
        ex = m.DEFAULT_EXCLUDE
        self.assertFalse(m.keep("src/app/migrations/0001_initial.py", ex))
        self.assertFalse(m.keep("src/cargotracker/settings.py", ex))
        self.assertFalse(m.keep("tests/test_x.py", ex))
        self.assertTrue(m.keep("src/cargotracker/voyage/domain/voyage.py", ex))
        # M7: C#'s composition root, the Functions worker's or ASP.NET Core's; its own code still counts
        self.assertFalse(m.keep("src/BookCatalog.Functions/Program.cs", ex))
        self.assertFalse(m.keep("Program.cs", ex))
        self.assertTrue(m.keep("src/BookCatalog.Functions/BookQueries.cs", ex))
        self.assertTrue(m.keep("src/BookCatalog.Functions/ProgramOptions.cs", ex))

    def test_context_tests_and_shards(self):
        with tempfile.TemporaryDirectory() as t:
            cwd = pathlib.Path.cwd()
            import os
            os.chdir(t)
            try:
                pathlib.Path("tests/cargo").mkdir(parents=True)
                self.assertEqual(m.context_tests("src/app/cargo/domain/x.py", "src"), "tests/cargo")
                self.assertIsNone(m.context_tests("src/app/voyage/domain/x.py", "src"))
                self.assertIsNone(m.context_tests("src/calc.py", "src"))
                self.assertIn("tests/cargo", m.runner_for(["src/app/cargo/a.py"], "src", "auto"))
                self.assertNotIn("tests/", m.runner_for(["src/app/cargo/a.py", "src/calc.py"], "src", "auto"))
            finally:
                os.chdir(cwd)
        groups = m.shards(["a.py", "b.py", "c.py"], 2)
        self.assertEqual(len(groups), 2)
        self.assertEqual(sorted(sum(groups, [])), ["a.py", "b.py", "c.py"])
        self.assertEqual(len(m.shards(["a.py"], 4)), 1)

    @unittest.skipUnless(m.has_pytest_cov(), "pytest-cov not installed")
    def test_coverage_picks_the_tests_that_execute_each_file(self):
        with tempfile.TemporaryDirectory() as t:
            t = pathlib.Path(t)
            (t / "src").mkdir()
            (t / "src/alpha.py").write_text("def a():\n    return 1\n")
            (t / "src/beta.py").write_text("def b():\n    return 2\n")
            (t / "tests").mkdir()
            (t / "tests/test_alpha.py").write_text("import sys\nsys.path.insert(0, 'src')\nfrom alpha import a\n\n\n"
                                                    "def test_a():\n    assert a() == 1\n")
            (t / "tests/test_beta.py").write_text("import sys\nsys.path.insert(0, 'src')\nfrom beta import b\n\n\n"
                                                   "def test_b():\n    assert b() == 2\n")
            import os
            cwd = os.getcwd()
            os.chdir(t)
            try:
                mapping = m.covering_tests(["src/alpha.py", "src/beta.py"], "src", ["tests"])
            finally:
                os.chdir(cwd)
            self.assertEqual(mapping["src/alpha.py"], ["tests/test_alpha.py::test_a"])
            self.assertEqual(mapping["src/beta.py"], ["tests/test_beta.py::test_b"])

    @unittest.skipUnless(shutil.which("mutmut"), "mutmut not installed")
    def test_parallel_run_matches_serial(self):
        with tempfile.TemporaryDirectory() as t:
            t = pathlib.Path(t)
            (t / "src").mkdir()
            (t / "src/calc.py").write_text("def add(a, b):\n    return a + b\n")
            (t / "src/more.py").write_text("def mul(a, b):\n    return a * b\n")
            (t / "tests").mkdir()
            (t / "tests/test_calc.py").write_text(
                "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\nfrom more import mul\n\n\n"
                "def test_ops():\n    assert add(2, 3) == 5\n    assert mul(2, 3) == 6\n")
            (t / "setup.cfg").write_text("[mutmut]\ntests_dir=tests/\n")
            out = {}
            for jobs in ("1", "2"):
                r = subprocess.run([sys.executable, str(ROOT / "tools/afs-mutation"), "--paths", "src/calc.py,src/more.py",
                                    "--threshold", "0.5", "--jobs", jobs], cwd=t, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                out[jobs] = r.stdout.split("score=")[1].split()[0]
                self.assertIn(f"jobs={jobs}", r.stdout)
            self.assertEqual(out["1"], out["2"])

    @unittest.skipUnless(shutil.which("mutmut"), "mutmut not installed")
    def test_real_run_enforces_the_threshold(self):
        with tempfile.TemporaryDirectory() as t:
            t = pathlib.Path(t)
            (t / "src").mkdir()
            (t / "src/calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef neg(a):\n    return -a\n")
            (t / "tests").mkdir()
            (t / "tests/test_calc.py").write_text(
                "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
            (t / "setup.cfg").write_text("[mutmut]\ntests_dir=tests/\nrunner=python -m pytest -q -x\n")
            run = lambda thr: subprocess.run([sys.executable, str(ROOT / "tools/afs-mutation"), "--paths",
                                              "src/calc.py", "--threshold", thr], cwd=t, capture_output=True, text=True)
            low = run("0.4")   # add() is tested, neg() is not: roughly half the mutants survive
            self.assertEqual(low.returncode, 0, low.stdout + low.stderr)
            self.assertIn("score=", low.stdout)
            result = [l for l in low.stdout.splitlines() if l.startswith("AFS-RESULT ")]
            self.assertEqual(len(result), 1, low.stdout)
            self.assertRegex(result[0], r"^AFS-RESULT gate=mutation score=0\.\d{3} threshold=0\.4 killed=\d+ survived=\d+")
            # A test that fails on unmutated code makes mutmut abort: no score, exit 2, never a silent drop.
            (t / "tests/test_calc.py").write_text(
                "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 6\n")
            broken = run("0.4")
            self.assertEqual(broken.returncode, 2, broken.stdout + broken.stderr)
            self.assertIn("mutmut failed on src/calc.py", broken.stderr)
            self.assertIn("AFS-RESULT gate=mutation score=n/a error=mutmut-failed", broken.stdout)
            (t / "tests/test_calc.py").write_text(
                "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
            high = run("0.99")
            self.assertEqual(high.returncode, 1, high.stdout + high.stderr)
            self.assertIn("survived: ", high.stdout)


class SpecMutationTest(unittest.TestCase):
    """ADR-0063: --spec kills mutants with the customer spec only, and reports without failing."""

    def run_main(self, argv, d):
        import contextlib
        import io
        import os
        seen = {}

        def shard(i, workdir, paths, runners, env):
            seen.update(runners)
            return JUNIT, "", [], {}
        version = mock.Mock(stdout="mutmut version 2.5.1")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with mock.patch.object(m.shutil, "which", return_value="/usr/bin/mutmut"), \
                    mock.patch.object(m.subprocess, "run", return_value=version), \
                    mock.patch.object(m, "run_shard", side_effect=shard), \
                    mock.patch.object(sys, "argv", ["afs-mutation", *argv]), \
                    mock.patch.dict(os.environ, {"AFS_TICKET": "FE-01"}), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                code = m.main()
        finally:
            os.chdir(cwd)
        return code, out.getvalue(), seen

    def test_cs_spec_mutation_where_the_services_cant_run_is_not_measured(self):
        """M7 (adopt ABW-304): on an arm64 host the baseline failed as `error=spec-baseline`, read as a failed gate."""
        import contextlib
        import io
        import os
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, ".migration").mkdir()
            pathlib.Path(d, "src").mkdir()
            pathlib.Path(d, "src/Books.cs").write_text("class B {}\n")
            cwd = os.getcwd()
            os.chdir(d)
            env = {"AFS_TICKET": "34", "AFS_LOCAL_SERVICES": "unavailable",
                   "AFS_LOCAL_SERVICES_REASON": "db: no linux/arm64 build"}
            try:
                with mock.patch.object(sys, "argv", ["afs-mutation", "--paths", "src/Books.cs", "--spec"]), \
                        mock.patch.dict(os.environ, env), mock.patch.dict(os.environ, {}, clear=False), \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                    os.environ.pop("GITHUB_ACTIONS", None)
                    code = m.main()
            finally:
                os.chdir(cwd)
            self.assertEqual(code, 0)
            self.assertIn("score=n/a reason=services-unavailable", out.getvalue())
            self.assertIn("db: no linux/arm64 build", err.getvalue())

    def test_the_spec_runs_each_mutant_and_a_low_score_is_a_report_not_a_failure(self):
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, ".migration").mkdir()
            pathlib.Path(d, "src").mkdir()
            pathlib.Path(d, "src/fees.py").write_text("x = 1\n")
            code, out, runners = self.run_main(["--paths", "src/fees.py", "--spec", "--jobs", "1"], d)
            self.assertEqual(code, 0, out)                                 # score 0.667 would fail a 0.8 gate
            self.assertIn("AFS-RESULT gate=spec-mutation score=0.667 killed=2 survived=1", out)
            self.assertNotIn("gate=mutation ", out)
            self.assertTrue(runners["src/fees.py"].endswith("afs-spec run"), runners)
            text = pathlib.Path(d, ".migration/evidence/mutants/FE-01.spec.md").read_text()
            self.assertIn("Surviving mutants (customer spec only): FE-01", text)
            self.assertIn("a mutant no customer spec case killed", text)
            self.assertFalse(pathlib.Path(d, ".migration/evidence/mutants/FE-01.md").exists())
            code, out, _ = self.run_main(["--paths", "src/fees.py", "--jobs", "1"], d)
            self.assertEqual(code, 1, out)                                 # the ordinary gate still enforces
            self.assertIn("AFS-RESULT gate=mutation score=0.667", out)


class ImportTimeSelectionTest(unittest.TestCase):
    """Synthetic LL-04: 5 of 8 mutants "survived": removed `@require_GET` decorators and mutated `urlpatterns`.
    Code that runs at import is under no test's coverage context, so coverage selection never ran the tests
    that request those routes."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        import os
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.cwd)
        files = {
            "src/library_info/views.py": ("from django.views.decorators.http import require_GET\n\n"
                                          "@require_GET\ndef about(request):\n    return 1\n"),
            "src/library_info/urls.py": "from . import views\n\nurlpatterns = [views.about]\n",
            "src/library_info/services.py": '"""Docstring."""\nimport os\n\n\ndef text():\n    return os.sep\n',
            "tests/library_info/test_about.py": "def test_x():\n    pass\n",
        }
        for name, text in files.items():
            pathlib.Path(name).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(name).write_text(text)

    def test_import_time_code_is_detected(self):
        self.assertTrue(m.has_import_time_code("src/library_info/views.py"), "decorator")
        self.assertTrue(m.has_import_time_code("src/library_info/urls.py"), "URL table")
        self.assertFalse(m.has_import_time_code("src/library_info/services.py"), "imports, docstring, defs")

    def test_a_context_folder_for_the_flat_src_layout(self):
        self.assertEqual(m.context_tests("src/library_info/urls.py", "src"), "tests/library_info")

    def test_files_with_import_time_code_also_run_their_context_tests(self):
        mapping = {"src/library_info/views.py": ["tests/library_info/test_about.py::test_x"],
                   "src/library_info/urls.py": [],
                   "src/library_info/services.py": ["tests/library_info/test_about.py::test_x"]}
        paths = sorted(mapping)
        with mock.patch.object(m, "has_pytest_cov", return_value=True), \
                mock.patch.object(m, "covering_tests", return_value=mapping):
            runners, selection = m.runners_for(paths, "src", "coverage")
        self.assertEqual(selection, "coverage")
        self.assertIn("tests/library_info", runners["src/library_info/urls.py"], "nothing covers it at import")
        self.assertIn("tests/library_info", runners["src/library_info/views.py"])
        self.assertNotIn("::test_x", runners["src/library_info/views.py"], "the folder already includes it")
        self.assertNotIn(" tests/library_info ", runners["src/library_info/services.py"] + " ")
        self.assertIn("'tests/library_info/test_about.py::test_x'", runners["src/library_info/services.py"])


class ShardWorkspaceTest(unittest.TestCase):
    """A shard's workspace keeps the migration data tests read, not the migration machinery (eval base-r1, DM-05D)."""

    def test_the_copy_keeps_characterization_data_and_leaves_machinery_and_caches_behind(self):
        with tempfile.TemporaryDirectory() as d:
            src = pathlib.Path(d, "src")
            for rel in (".migration/characterization/booking/observations.json", ".migration/profile.yaml",
                        ".migration/data/snapshot.json", ".migration/harness/tools/validate.py",
                        ".migration/runs/T/x.log", ".migration/evidence/runs/T.md", ".migration/costs/s.json",
                        ".git/HEAD", "src/app/__pycache__/m.pyc", "src/app/m.py", ".source/README"):
                p = src / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x")
            dst = pathlib.Path(d, "w0")
            shutil.copytree(src, dst, ignore=m.COPY_IGNORE, symlinks=True)
            for kept in (".migration/characterization/booking/observations.json", ".migration/profile.yaml",
                         ".migration/data/snapshot.json", "src/app/m.py"):
                self.assertTrue((dst / kept).exists(), kept)
            for gone in (".migration/harness", ".migration/runs", ".migration/evidence", ".migration/costs",
                         ".git", "src/app/__pycache__", ".source"):
                self.assertFalse((dst / gone).exists(), gone)


class ChangedFilesTest(unittest.TestCase):
    """ADR-0055: the working tree counts, so mutation before a commit measures the changed code."""

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.root, check=True,
                       capture_output=True)

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._d.name)
        self.git("init", "-q", "-b", "main")
        (self.root / "src").mkdir()
        (self.root / "src/old.py").write_text("A = 1\n")
        (self.root / "src/edited.py").write_text("B = 1\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")
        self.git("checkout", "-q", "-b", "work")
        (self.root / "src/committed.py").write_text("C = 1\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "work")
        (self.root / "src/edited.py").write_text("B = 2\n")      # uncommitted change to a tracked file
        (self.root / "src/untracked.py").write_text("D = 1\n")   # a new file not yet added
        (self.root / "src/notes.txt").write_text("x\n")

    def tearDown(self):
        self._d.cleanup()

    def test_committed_uncommitted_and_untracked_files_count(self):
        with mock.patch.dict(m.os.environ, {"AFS_BASE": ""}):
            cwd = pathlib.Path.cwd()
            try:
                m.os.chdir(self.root)
                ref, paths = m.changed_files("main", "src")
            finally:
                m.os.chdir(cwd)
        self.assertEqual(ref, "main")
        self.assertEqual(paths, ["src/committed.py", "src/edited.py", "src/untracked.py"])

    def test_an_unknown_base_falls_through_to_the_next(self):
        with mock.patch.dict(m.os.environ, {"AFS_BASE": "no-such-ref"}):
            cwd = pathlib.Path.cwd()
            try:
                m.os.chdir(self.root)
                ref, paths = m.changed_files(None, "src")
            finally:
                m.os.chdir(cwd)
        self.assertEqual(ref, "main")
        self.assertIn("src/untracked.py", paths)



class KeptMtimesTest(unittest.TestCase):
    def test_an_unchanged_file_keeps_its_time_and_a_changed_one_does_not(self):
        with tempfile.TemporaryDirectory() as d:
            same, edited = pathlib.Path(d, "same.py"), pathlib.Path(d, "edited.py")
            for f in (same, edited):
                f.write_text("A = 1\n")
                m.os.utime(f, (1000, 1000))
            with m.kept_mtimes([str(same), str(edited)]):
                same.write_text("A = 2\n")      # a mutant, then restored
                same.write_text("A = 1\n")
                edited.write_text("A = 3\n")
            self.assertEqual(same.stat().st_mtime, 1000)
            self.assertNotEqual(edited.stat().st_mtime, 1000)


class WriteFailureTest(unittest.TestCase):
    def test_a_failure_replaces_the_survivors_with_its_error(self):
        with tempfile.TemporaryDirectory() as d:
            cwd = pathlib.Path.cwd()
            try:
                m.os.chdir(d)
                pathlib.Path(".migration/evidence/mutants").mkdir(parents=True)
                pathlib.Path(".migration/evidence/mutants/DM-05D.md").write_text("# Surviving mutants: DM-05D\n")
                with mock.patch.dict(m.os.environ, {"AFS_TICKET": "DM-05D"}):
                    m.write_failure([("src/exporter.py", "collected 3 items\nE   ImportError: x")], "abc")
                text = pathlib.Path(".migration/evidence/mutants/DM-05D.md").read_text()
            finally:
                m.os.chdir(cwd)
        self.assertIn("# Mutation failed: DM-05D", text)
        self.assertIn("ImportError: x", text)
        self.assertNotIn("Surviving mutants", text)

if __name__ == "__main__":
    unittest.main()


REPORT = {"schemaVersion": "1", "thresholds": {"high": 80, "low": 60}, "files": {
    "/repo/src/BookCatalog/Books/ListBooks.cs": {"language": "cs", "source": "", "mutants": [
        {"id": "1", "mutatorName": "Equality", "status": "Killed", "location": {"start": {"line": 10, "column": 5}}},
        {"id": "2", "mutatorName": "Boolean", "status": "Survived", "replacement": "false",
         "location": {"start": {"line": 12, "column": 9}}},
        {"id": "3", "mutatorName": "String", "status": "NoCoverage", "location": {"start": {"line": 20, "column": 1}}},
        {"id": "4", "mutatorName": "Arithmetic", "status": "Timeout", "location": {"start": {"line": 22, "column": 1}}},
        {"id": "5", "mutatorName": "Linq", "status": "CompileError", "location": {"start": {"line": 30, "column": 1}}},
    ]},
    "/repo/src/Other/ListBooks.cs": {"language": "cs", "source": "", "mutants": [
        {"id": "9", "mutatorName": "Equality", "status": "Survived", "location": {"start": {"line": 1, "column": 1}}}]},
}}


class StrykerReportTest(unittest.TestCase):
    """ADR-0100: C# goes to Stryker.NET; its mutation-testing report is scored by mutmut's rule."""

    def test_the_report_is_scored_like_mutmut_and_filtered_to_the_changed_files(self):
        killed, survived, skipped, locs, diffs = m.score_from_report(REPORT, ["src/BookCatalog/Books/ListBooks.cs"])
        self.assertEqual((killed, survived, skipped), (2, 2, 1), "timeout kills, no coverage survives")
        self.assertEqual(locs, ["src/BookCatalog/Books/ListBooks.cs:12 Boolean 2",
                                "src/BookCatalog/Books/ListBooks.cs:20 String 3"])
        self.assertEqual(diffs["src/BookCatalog/Books/ListBooks.cs:12 Boolean 2"], "+ false")
        self.assertEqual(m.score_from_report(REPORT)[:3], (2, 3, 1), "no filter: every file")

    def run_main(self, d, paths, fake_run, py=False):
        import contextlib
        import io
        import os
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with mock.patch.object(m.shutil, "which", return_value="/usr/bin/dotnet"), \
                    mock.patch.object(m.subprocess, "run", side_effect=fake_run), \
                    mock.patch.object(sys, "argv", ["afs-mutation", "--paths", ",".join(paths), "--jobs", "1"]), \
                    mock.patch.dict(os.environ, {"AFS_TICKET": "BC-01"}), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                code = m.main()
        finally:
            os.chdir(cwd)
        return code, out.getvalue()

    def fake_stryker(self, calls, report=REPORT, rc=0):
        import json

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[:3] == ["dotnet", "stryker", "--help"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="Stryker.NET usage", stderr="")
            if cmd[:3] == ["dotnet", "stryker", "--version"]:    # as Stryker.NET 5 answers: a value is required
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Missing value for option 'version'")
            if cmd[:2] == ["dotnet", "stryker"]:
                out = pathlib.Path(cmd[cmd.index("--output") + 1]) / "reports"
                out.mkdir(parents=True)
                if report is not None:
                    (out / "mutation-report.json").write_text(json.dumps(report))
                return subprocess.CompletedProcess(cmd, rc, stdout="Stryker done", stderr="")
            raise AssertionError(cmd)
        return run

    def test_a_csharp_change_is_scored_from_stryker_and_survivors_are_written(self):
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, ".migration").mkdir()
            calls = []
            code, out = self.run_main(d, ["src/BookCatalog/Books/ListBooks.cs"], self.fake_stryker(calls))
            self.assertEqual(code, 1, out)                       # 0.5 < 0.8
            self.assertIn("AFS-RESULT gate=mutation score=0.500 threshold=0.8 killed=2 survived=2", out)
            run = next(c for c in calls if "--reporter" in c)
            self.assertIn("**/ListBooks.cs", run)
            self.assertEqual(run[run.index("--break-at") + 1], "0", "Stryker's own thresholds never decide")
            text = pathlib.Path(d, ".migration/evidence/mutants/BC-01.md").read_text()
            self.assertIn("ListBooks.cs:12 Boolean 2", text)
            self.assertNotIn("Other", text)

    def test_a_failed_stryker_run_has_no_score(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            code, out = self.run_main(d, ["src/A.cs"], self.fake_stryker(calls, report=None, rc=1))
            self.assertEqual(code, 2)
            self.assertIn("score=n/a error=stryker-failed", out)

    def test_without_stryker_the_gate_says_how_to_add_it(self):
        def run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Could not execute because dotnet-stryker")
        with tempfile.TemporaryDirectory() as d:
            code, out = self.run_main(d, ["src/A.cs"], run)
            self.assertEqual(code, 2)

    def test_changed_files_and_excludes_cover_csharp(self):
        self.assertIn(".cs", m.MUTABLE)
        self.assertTrue(m.keep("src/BookCatalog/Books/ListBooks.cs", m.DEFAULT_EXCLUDE))
        for generated in ("src/App/obj/Debug/X.cs", "src/App/Migrations/0001_Init.cs", "src/App/Form.Designer.cs",
                          "tests/App.Tests/ListBooksTests.cs"):
            self.assertFalse(m.keep(generated, m.DEFAULT_EXCLUDE), generated)
