"""tools/harness_coverage.py (ADR-0027): coverage computed from the installed harness and the repo's history."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools/harness_coverage.py"


class CoverageTest(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.git("init", "-q", "-b", "main")
        h = self.d / ".migration/harness"
        shutil.copytree(ROOT / "schemas", h / "schemas")
        (h / "tools").mkdir(parents=True)
        entry = 'def main():\n    return 0\n\n\nif __name__ == "__main__":\n    import afs_trace\n    afs_trace.run(main)\n'
        for t in ("validate.py", "crap.py", "never.py", "check_inputs.py"):
            (h / "tools" / t).write_text(entry)
        (h / "tools" / "afs_trace.py").write_text('"""A tool\'s entry point is `afs_trace.run(main)`."""\ndef run(main):\n    pass\n')  # a library that names the call, not a tool

    def tearDown(self):
        shutil.rmtree(self.d)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.d), *args], check=True, capture_output=True)

    def commit(self, files, msg):
        for name, text in files.items():
            p = self.d / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)

    def report(self):
        r = subprocess.run([sys.executable, str(TOOL), "--offline"], cwd=self.d, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_a_retired_role_is_not_a_gap(self):
        # ADR-0042/0046: the schema keeps retired roles so old returns validate, but no agent file is installed
        agents = self.d / ".github/agents"
        agents.mkdir(parents=True)
        for r in ("afs-migrator", "afs-verifier"):
            (agents / f"{r}.agent.md").write_text("---\nname: x\n---\n")
        self.commit({"README.md": "x"}, "base")
        out = self.report()
        self.assertIn("Retired, not counted (no agent file installed): ", out)
        self.assertIn("`afs-specialist-migrator`", out.split("Retired, not counted")[1].split("\n")[0])
        self.assertNotIn("role:afs-specialist-migrator", out)
        self.assertNotIn("`afs-specialist-migrator` `specialty", out)
        self.assertIn("`afs-migrator`: 0 return file version(s)", out)

    def test_without_an_agents_folder_every_role_counts(self):
        self.commit({"README.md": "x"}, "base")
        out = self.report()
        self.assertNotIn("Retired, not counted", out)
        self.assertIn("`afs-specialist-migrator`: 0 return file version(s)", out)

    def test_a_drills_kept_return_counts(self):
        # M7: the Verifier's first changes-required and blocked lived only on drill branches, deleted at cleanup
        self.commit({".migration/evidence/drills/verifier-gate-cannot-run/DRILL-04.afs-verifier.yaml":
                     "role: afs-verifier\nticket: DRILL-04\nverdict: blocked\n",
                     ".migration/evidence/drills/report.json": '{"drills": 2}'}, "drill evidence")
        out = self.report()
        self.assertIn("✅ `afs-verifier` `verdict: blocked`", out)
        self.assertIn("✅ `afs-verifier`: 1 return file version(s)", out)

    def test_history_counts_every_version_and_both_paths(self):
        row = "| 2026-11-01T00:00:00+00:00 | {g} | {code} | 1.0 | `python .migration/harness/tools/{t}` | `x` |  |  |\n"
        head = "| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n|---|---|---|---|---|---|---|---|\n"
        self.commit({".migration/ledger/a.yaml": "id: a\nstatus: pending\nverification: pending\n",
                     ".migration/returns/T-1.afs-verifier.yaml": "role: afs-verifier\nticket: T-1\nverdict: changes-required\n",
                     ".migration/evidence/runs/T-1.md": head + row.format(g="crap", code=1, t="crap.py")}, "first")
        self.commit({".migration/ledger/a.yaml": "id: a\nstatus: dropped\nverification: review-only\n",
                     ".migration/returns/T-1.afs-verifier.yaml": "role: afs-verifier\nticket: T-1\nverdict: pass\n",
                     ".migration/evidence/runs/T-1.md": head + row.format(g="crap", code=1, t="crap.py")
                     + row.format(g="crap", code=0, t="crap.py") + row.format(g="validate", code=0, t="validate.py")},
                    "second")
        self.commit({".migration/costs/s1.json": '{"schema": "afs-cost/1", "harness_tools": ['
                     '{"tool": "check_inputs.py", "exit": 1, "count": 1}, {"tool": "check_inputs.py", "exit": 0, '
                     '"count": 2}, {"tool": "not-a-tool", "exit": 0, "count": 1}]}'}, "agent session")
        out = self.report()
        self.assertIn("✅ `afs-verifier`: 2 return file version(s)", out)
        self.assertIn("❌ `afs-planner`: 0 return file version(s)", out)
        self.assertIn("✅ `afs-verifier` `verdict: changes-required`", out, "an overwritten version still counts")
        self.assertIn("✅ `afs-verifier` `verdict: pass`", out)
        self.assertIn("❌ `afs-verifier` `verdict: blocked`", out)
        self.assertIn("✅ `status: pending`", out)
        self.assertIn("✅ `status: dropped`", out)
        self.assertIn("❌ `status: deferred`", out)
        self.assertIn("✅ `crap.py`: passed 1, failed 1 (journal)", out)
        self.assertIn("⚠️ `validate.py`: passed 1, failed 0 (journal)", out, "never seen failing")
        self.assertIn("❌ `never.py`: passed 0, failed 0", out)
        self.assertIn("✅ `check_inputs.py`: passed 2, failed 1 (agent session)", out, "runs recorded by the session hook")
        self.assertNotIn("afs_trace.py", out, "a library is not a tool")
        self.assertRegex(out, r"\*\*\d+ of \d+ paths exercised; \d+ to go\.\*\*")


if __name__ == "__main__":
    unittest.main()


class KeptEvidenceTest(CoverageTest):
    """A path once exercised stays exercised: --keep records each side's first evidence, later runs read it
    back after the run that showed it has aged out (pilot: check_plan.py's failing drill fell out of the
    120-run window)."""
    def run_cov(self, *extra):
        r = subprocess.run([sys.executable, str(TOOL), "--offline", *extra], cwd=self.d, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_kept_evidence_outlives_the_run_that_showed_it(self):
        head = "| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n|---|---|---|---|---|---|---|---|\n"
        row = "| 2026-11-01T00:00:00+00:00 | {g} | {c} | 1.0 | `python .migration/harness/tools/crap.py` | `x` |  |  |\n"
        self.commit({".migration/evidence/runs/T-1.md": head + row.format(g="crap", c=1) + row.format(g="crap", c=0)}, "both")
        self.assertIn("✅ `crap.py`", self.run_cov("--keep"))
        kept = json.loads((self.d / ".migration/evidence/coverage.json").read_text())
        self.assertEqual(set(kept["paths"]["tool:crap.py"]), {"pass", "fail"})
        self.commit({".migration/evidence/runs/T-1.md": head}, "the evidence ages out")   # history keeps it, so
        self.git("checkout", "-q", "--orphan", "fresh")                                       # start a history without it
        self.git("rm", "-rq", "--cached", ".")
        self.commit({".migration/evidence/runs/T-2.md": head + row.format(g="crap", c=0),
                     ".migration/evidence/coverage.json": (self.d / ".migration/evidence/coverage.json").read_text()},
                    "only a passing run is visible now")
        self.git("branch", "-D", "main")
        out = self.run_cov()
        self.assertIn("✅ `crap.py`", out)
        self.assertIn("fail kept: journal: crap", out)

    def test_without_kept_evidence_a_pass_alone_is_not_enough(self):
        head = "| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n|---|---|---|---|---|---|---|---|\n"
        row = "| 2026-11-01T00:00:00+00:00 | crap | 0 | 1.0 | `python .migration/harness/tools/crap.py` | `x` |  |  |\n"
        self.commit({".migration/evidence/runs/T-1.md": head + row}, "pass only")
        self.assertIn("⚠️ `crap.py`", self.run_cov("--keep"))
        kept = json.loads((self.d / ".migration/evidence/coverage.json").read_text())
        self.assertEqual(set(kept["paths"]["tool:crap.py"]), {"pass"})


class MidSetupTest(CoverageTest):
    """A target whose harness workflows aren't on its default branch yet (synthetic target mid-setup): GitHub
    answers 404 for their runs. That is no evidence, not a crash."""
    def test_a_workflow_missing_from_the_default_branch_counts_as_no_runs(self):
        self.commit({".github/workflows/afs-harness-check.yml": "# Generated by AI Factory Swarm bootstrap\nname: x\n"},
                    "workflow")
        bin_dir = self.d / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "gh"
        fake.write_text("#!/bin/sh\ncase \"$2\" in\n  *actions/workflows/*) echo 'gh: Not Found (HTTP 404)' >&2; exit 1;;\n"
                        "  *labels*|*issues*) echo '[]';;\n  *) echo '{}';;\nesac\n")
        fake.chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
        r = subprocess.run([sys.executable, str(TOOL), "--repo", "o/r", "--runs", "5"], cwd=self.d,
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("AFS-RESULT gate=coverage", r.stdout)


class PagingTest(unittest.TestCase):
    def test_more_than_100_runs_reads_several_pages_of_one_size(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import harness_coverage as hc
        asked = []

        def fake(path, raw=False):
            asked.append(path)
            page = int(path.rsplit("page=", 1)[1])
            n = 100 if page < 3 else 40
            return {"workflow_runs": [{"id": page * 1000 + i} for i in range(n)]}
        orig, hc.gh = hc.gh, fake
        try:
            runs = hc.workflow_runs("o/r", "w.yml", 250)
        finally:
            hc.gh = orig
        self.assertEqual(len(runs), 240)
        self.assertTrue(all("per_page=100&" in p for p in asked), asked)


class LabelEventsTest(unittest.TestCase):
    def test_a_label_added_and_removed_again_counts_from_its_events(self):
        # WSL (M7 adopt#94): afs:claimed and afs:worker:local were removed, and the report said "never seen"
        sys.path.insert(0, str(ROOT / "tools"))
        import harness_coverage as hc

        def fake(path, raw=False):
            if path.endswith("&page=1"):
                return ([{"event": "labeled", "label": {"name": "afs:claimed"}}] * 2 +
                        [{"event": "unlabeled", "label": {"name": "afs:claimed"}}] +
                        [{"event": "closed"}] * 97)
            return [{"event": "labeled", "label": {"name": "afs:worker:local"}}]
        orig, hc.gh = hc.gh, fake
        try:
            got = hc.labelled_events("o/r")
        finally:
            hc.gh = orig
        self.assertEqual((got["afs:claimed"], got["afs:worker:local"], got["afs:handoff"]), (2, 1, 0))


class TransientTest(unittest.TestCase):
    """One transient GitHub error (pilot: HTTP 502) is retried, not fatal; a real error still is."""
    def run_gh(self, results):
        sys.path.insert(0, str(ROOT / "tools"))
        import harness_coverage as hc
        calls = iter(results)

        def fake(cmd, capture_output, text):
            code, err, out = next(calls)
            return subprocess.CompletedProcess(cmd, code, out, err)
        orig_run, orig_sleep, orig_reset = hc.subprocess.run, hc.time.sleep, hc.quota_reset
        hc.subprocess.run, hc.time.sleep, hc.quota_reset = fake, lambda s: None, lambda: None
        try:
            return hc.gh("repos/o/r/x")
        finally:
            hc.subprocess.run, hc.time.sleep, hc.quota_reset = orig_run, orig_sleep, orig_reset

    def test_retries_a_5xx(self):
        self.assertEqual(self.run_gh([(1, "gh: Server Error (HTTP 502)", ""), (0, "", '{"ok": 1}')]), {"ok": 1})

    def test_a_rate_limit_is_waited_out(self):
        # M7: two coverage runs at once got 403 "API rate limit exceeded" on actions/runs and both died
        limited = (1, "gh: API rate limit exceeded for installation (HTTP 403)", "")
        self.assertEqual(self.run_gh([limited, limited, (0, "", '{"ok": 2}')]), {"ok": 2})
        self.assertEqual(self.run_gh([(1, "gh: You have exceeded a secondary rate limit (HTTP 403)", ""),
                                      (0, "", '{"ok": 3}')]), {"ok": 3})

    def test_a_403_that_is_not_a_rate_limit_is_not_retried(self):
        with self.assertRaises(RuntimeError):
            self.run_gh([(1, "gh: Resource not accessible by integration (HTTP 403)", ""), (0, "", "{}")])

    def test_a_404_is_not_retried(self):
        with self.assertRaises(RuntimeError):
            self.run_gh([(1, "gh: Not Found (HTTP 404)", ""), (0, "", "{}")])


class ReadLogsTest(unittest.TestCase):
    """WSL (M7 final coverage): 300 runs of one workflow read one log at a time took about four hours."""
    def test_logs_are_read_in_parallel_and_kept_in_run_order(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import time
        import harness_coverage as hc
        jobs = {1: [{"id": 11}, {"id": 12}], 2: [{"id": 21}], 3: []}

        def fake_gh(path, raw=False):
            return {"jobs": jobs[int(path.split("/runs/")[1].split("/")[0])]}

        def fake_log(repo, job_id):
            time.sleep(0.2)
            if job_id == 12:
                raise hc.LogError("HTTP 500")
            return f"log {job_id}"
        orig = hc.gh, hc.job_log
        hc.gh, hc.job_log = fake_gh, fake_log
        try:
            t0 = time.time()
            got = hc.read_logs("o/r", "w.yml", [{"id": 1}, {"id": 2}, {"id": 3}], 3)
            took = time.time() - t0
        finally:
            hc.gh, hc.job_log = orig
        self.assertEqual([(j["id"], l) for j, l in got[1] if not isinstance(l, Exception)], [(11, "log 11")])
        self.assertIsInstance(got[1][1][1], hc.LogError)
        self.assertEqual(got[2], [({"id": 21}, "log 21")])
        self.assertEqual(got[3], [])
        self.assertLess(took, 0.5, "three logs at once, not one after another")


class UnionSidesTest(unittest.TestCase):
    def test_a_tool_failing_on_one_target_and_passing_on_another_is_exercised(self):
        """WSL (M7 final coverage): afs-adopt failed 1 on the stand-in and passed 4 on adopt, and the union said ⚠️."""
        sys.path.insert(0, str(ROOT / "tools"))
        import contextlib, io, json, tempfile
        import harness_coverage as hc
        with tempfile.TemporaryDirectory() as d:
            a, b = pathlib.Path(d, "a.json"), pathlib.Path(d, "b.json")
            a.write_text(json.dumps({"repo": "o/stand-in", "paths": {
                "tool:afs-adopt": {"ok": None, "text": "", "sides": ["fail"]},
                "tool:afs-flaky": {"ok": None, "text": "", "sides": ["pass"]}}}))
            b.write_text(json.dumps({"repo": "o/adopt", "paths": {
                "tool:afs-adopt": {"ok": None, "text": "", "sides": ["pass"]},
                "tool:afs-flaky": {"ok": None, "text": "", "sides": ["pass"]}}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                hc.union([a, b])
        text = out.getvalue()
        self.assertIn("✅ `tool:afs-adopt` (by o/adopt, o/stand-in)", text)
        self.assertIn("⚠️ `tool:afs-flaky`", text, "passing everywhere is still one side")
        self.assertIn("exercised=1 gaps=1", text)


    def test_a_report_without_sides_is_read_from_its_line(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import harness_coverage as hc
        self.assertEqual(hc.sides_of("tool", {"text": "`afs-adopt`: passed 0, failed 1 (journal)"}), {"fail"})
        self.assertEqual(hc.sides_of("tool", {"text": "`x`: passed 4, failed 0; fail kept: run 9"}), {"pass", "fail"})
        self.assertEqual(hc.sides_of("workflow", {"text": "`w.yml`: failure=2, success=3"}), {"success", "failure"})
        import contextlib, io, json, tempfile
        with tempfile.TemporaryDirectory() as d:
            a, b = pathlib.Path(d, "a.json"), pathlib.Path(d, "b.json")
            a.write_text(json.dumps({"repo": "o/s", "paths": {"tool:x": {"ok": None, "text": "`x`: passed 0, failed 1"}}}))
            b.write_text(json.dumps({"repo": "o/a", "paths": {"tool:x": {"ok": None, "text": "`x`: passed 4, failed 0"}}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                hc.union([a, b])
        self.assertIn("✅ `tool:x` (by o/a, o/s)", out.getvalue(), "WSL on #516: pre-sides reports are named too")


class WorkflowMarkerTest(unittest.TestCase):
    def test_every_workflow_template_starts_with_the_marker_coverage_reads(self):
        """WSL (M7 gap drills): afs-record.yml's first line lacked the marker, so harness_coverage never read a run of
        it on any target, and the record drill's caught failure counted for nothing."""
        for tpl in sorted((ROOT / "templates/target").glob("*.y*ml")):
            with self.subTest(tpl.name):
                first = tpl.read_text(encoding="utf-8").split("\n", 1)[0]
                self.assertIn("AI Factory Swarm bootstrap", first)
