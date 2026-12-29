"""afs-gates, afs-preflight and check_pr_hygiene.py: what CI checks on a PR, runnable in a session (ADR-0096)."""
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
WORKFLOW = (ROOT / "templates/target/afs-harness-check.yml").read_text()


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def run(cwd, tool, *args, env=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "AFS_"))}
    e.update(env or {})
    return subprocess.run([sys.executable, str(TOOLS / tool), *args], cwd=cwd, capture_output=True, text=True, env=e)


def repo():
    d = pathlib.Path(tempfile.mkdtemp())
    git(d, "init", "-q", "-b", "main")
    git(d, "config", "user.email", "t@example.com")
    git(d, "config", "user.name", "t")
    (d / ".migration/costs").mkdir(parents=True)
    (d / ".migration/costs/s1.json").write_text("{}")
    git(d, "add", "-A")
    git(d, "commit", "-qm", "base")
    git(d, "checkout", "-qb", "work")
    return d


class Gates(unittest.TestCase):
    def setUp(self):
        self.d = repo()
        (self.d / ".migration/profile.yaml").write_text(
            "gates:\n  build: ['echo built']\n  tests: ['echo ok', 'exit 3']\n  mutation_changed: ['echo \"base=$AFS_BASE\"']\n"
            "  acceptance: ['echo never on a PR']\n")

    def test_every_pr_gate_runs_through_afs_run_with_cis_names(self):
        r = run(self.d, "afs-gates", "--ticket", "LI-05", "--base", "origin/local/LI-01")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("AFS-RESULT gate=gates ran=4 failed=1 failing=tests-1", r.stdout)
        runs = (self.d / ".migration/runs/LI-05/runs.jsonl").read_text()
        for name in ("build-0", "tests-0", "tests-1", "mutation_changed-0"):
            self.assertIn(f'"{name}"', runs)
        self.assertNotIn("acceptance", runs, "acceptance gates aren't PR gates")
        self.assertIn("base=origin/local/LI-01", r.stdout, "mutation on changed code diffs against the PR's base")

    def test_the_coupling_guard_runs_when_there_are_tests(self):
        (self.d / "tests").mkdir()
        r = run(self.d, "afs-gates", "--ticket", "LI-05", "--only", "coupling")
        self.assertIn('"test-health"', (self.d / ".migration/runs/LI-05/runs.jsonl").read_text())
        self.assertIn("ran=1", r.stdout)

    def test_no_target_code_yet_passes(self):
        r = run(self.d, "afs-gates", "--ticket", "LI-05", "--marker", "manage.py")
        self.assertEqual(r.returncode, 0)
        self.assertIn("No target code yet", r.stdout)

    def test_a_ticket_is_needed_outside_ci(self):
        self.assertEqual(run(self.d, "afs-gates").returncode, 2)
        self.assertEqual(run(self.d, "afs-gates", env={"AFS_TICKET": "LI-05", "AFS_BASE_REF": "origin/main"},
                             ).returncode, 1)


class Hygiene(unittest.TestCase):
    def setUp(self):
        self.d = repo()

    def test_a_changed_session_record_fails_and_a_new_one_passes(self):
        (self.d / ".migration/costs/s2.json").write_text("{}")
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "new record")
        self.assertEqual(run(self.d, "check_pr_hygiene.py", "session-records", "--base", "main").returncode, 0)
        (self.d / ".migration/costs/s1.json").write_text('{"edited": true}')
        git(self.d, "commit", "-qam", "edit")
        r = run(self.d, "check_pr_hygiene.py", "session-records", "--base", "main")
        self.assertEqual(r.returncode, 1)
        self.assertIn(".migration/costs/s1.json", r.stderr)

    def test_quirk_drafts_fail(self):
        self.assertEqual(run(self.d, "check_pr_hygiene.py", "quirk-drafts").returncode, 0)
        (self.d / ".migration/quirks").mkdir()
        (self.d / ".migration/quirks/q1.md").write_text("draft")
        self.assertEqual(run(self.d, "check_pr_hygiene.py", "quirk-drafts").returncode, 1)

    def test_a_pr_into_another_branch_fails_only_on_drafts_it_adds(self):
        """M7 (adopt#36): a recording PR into the Characterizer's branch inherited that branch's draft."""
        git(self.d, "checkout", "-q", "-b", "characterizer")
        (self.d / ".migration/quirks").mkdir()
        (self.d / ".migration/quirks/q1.md").write_text("draft")
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "characterizer's draft")
        git(self.d, "checkout", "-q", "-b", "recording")
        (self.d / "recording.json").write_text("{}")
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "recording")
        stacked = ("quirk-drafts", "--base", "characterizer", "--default", "main")
        r = run(self.d, "check_pr_hygiene.py", *stacked)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("inherited from `characterizer`", r.stdout)
        self.assertEqual(run(self.d, "check_pr_hygiene.py", "quirk-drafts", "--base", "main", "--default", "main"
                             ).returncode, 1, "the PR into the default branch checks every draft")
        (self.d / ".migration/quirks/q2.md").write_text("new draft")
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "a draft of its own")
        r = run(self.d, "check_pr_hygiene.py", *stacked)
        self.assertEqual(r.returncode, 1)
        self.assertIn("q2.md", r.stderr)
        self.assertNotIn("q1.md", r.stderr)

    def fake_rtk(self, body):
        exe = self.d.parent / f"{self.d.name}-rtk"
        exe.write_text("#!/bin/sh\nmkdir -p .github/hooks\nprintf 'BLOCK\\n' > .github/copilot-instructions.md\n"
                       "printf '{}\\n' > .github/hooks/rtk-rewrite.json\n" + body)
        exe.chmod(0o755)
        return str(exe)

    def test_the_rtk_block_is_compared_in_a_scratch_copy(self):
        rtk = self.fake_rtk("")
        (self.d / ".github/hooks").mkdir(parents=True)
        (self.d / ".github/copilot-instructions.md").write_text("BLOCK\n")
        (self.d / ".github/hooks/rtk-rewrite.json").write_text("{}\n")
        self.assertEqual(run(self.d, "check_pr_hygiene.py", "rtk-block", "--rtk", rtk).returncode, 0)
        (self.d / ".github/copilot-instructions.md").write_text("BLOCK, edited\n")
        r = run(self.d, "check_pr_hygiene.py", "rtk-block", "--rtk", rtk)
        self.assertEqual(r.returncode, 1)
        self.assertIn("copilot-instructions.md", r.stderr)
        self.assertEqual((self.d / ".github/copilot-instructions.md").read_text(), "BLOCK, edited\n",
                         "the checkout is never rewritten")


class Preflight(unittest.TestCase):
    def test_every_harness_check_tool_is_in_preflight_or_named_ci_only(self):
        """A check added to the workflow must reach sessions too, or say why it can't."""
        sys.path.insert(0, str(TOOLS))
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_preflight", str(TOOLS / "afs-preflight"))
        pf = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_preflight", loader))
        loader.exec_module(pf)
        in_workflow = set(re.findall(r"harness/tools/([\w.\-]+)", WORKFLOW)) - {"afs-gates"}
        covered = {cmd[0] for _, cmd in pf.CHECKS} | set(pf.CI_ONLY)
        self.assertEqual(sorted(in_workflow - covered), [], "add it to afs-preflight's CHECKS or CI_ONLY")
        self.assertEqual(sorted({cmd[0] for _, cmd in pf.CHECKS} - in_workflow - {"check_runtime.py"}), [],
                         "preflight runs only what CI runs")

    def test_preflight_reports_every_failing_check(self):
        d = repo()
        (d / ".migration/quirks").mkdir()
        (d / ".migration/quirks/q1.md").write_text("draft")
        (d / ".migration/costs/s1.json").write_text('{"edited": true}')
        git(d, "commit", "-qam", "edit")
        r = run(d, "afs-preflight", "--base", "main", "--only", "session-records,quirk-drafts")
        self.assertEqual(r.returncode, 1)
        self.assertIn("failing=session-records,quirk-drafts", r.stdout)
        self.assertIn("CI will fail the same way", r.stderr)

    def test_an_unknown_check_is_refused(self):
        self.assertEqual(run(repo(), "afs-preflight", "--only", "nope").returncode, 2)


class Wiring(unittest.TestCase):
    def test_the_gates_job_runs_afs_gates(self):
        self.assertIn("python .migration/harness/tools/afs-gates --ticket ci", WORKFLOW)
        self.assertNotIn("for gate in (", WORKFLOW)

    def test_the_inline_checks_are_tools_now(self):
        for sub in ("session-records", "quirk-drafts", "rtk-block"):
            self.assertIn(f"check_pr_hygiene.py {sub}", WORKFLOW)
        self.assertNotIn("ls .migration/quirks", WORKFLOW)

    def test_bootstrap_installs_them(self):
        text = (TOOLS / "bootstrap.py").read_text()
        for t in ("afs-gates", "afs-preflight", "check_pr_hygiene.py"):
            self.assertIn(f'"{t}"', text)

    def test_the_worker_tells_the_session_its_base_ticket_and_role(self):
        text = (TOOLS / "afs-worker").read_text()
        # a continuation (base == its own branch) diffs against its PR's base (adopt#83)
        self.assertIn('"AFS_BASE_REF", f"origin/{rec.get(\'pr_base\') or rec[\'base\']}"', text)
        self.assertIn('"AFS_TICKET"', text)

    def test_the_finish_check_runs_preflight(self):
        text = (TOOLS / "afs-finish-check").read_text()
        self.assertIn('"afs-preflight"', text)
        self.assertIn('"preflight:"', text)


if __name__ == "__main__":
    unittest.main()


class CloudSetup(unittest.TestCase):
    """Synthetic re-pin #242: both failed on GitHub's runner, which has neither uv nor python3.12 nor jsonschema."""

    def steps(self, name):
        import yaml
        text = (ROOT / "templates/target" / name).read_text().replace("{{", "{").replace("}}", "}")
        doc = yaml.safe_load(text.replace("{python_version}", "3.13").replace("{pip_packages}", "jsonschema pyyaml"))
        return [s for job in doc["jobs"].values() for s in job["steps"]]

    def test_cloud_setup_has_python_312_on_the_path_before_session_setup(self):
        steps = self.steps("copilot-setup-steps.yml")
        versions = [str(s.get("with", {}).get("python-version")) for s in steps if "setup-python" in str(s.get("uses"))]
        self.assertEqual(versions[0], "3.12", "3.12 first, so the job's Python comes first on PATH after it")
        setup = next(i for i, s in enumerate(steps) if "afs-session-setup" in str(s.get("run")))
        first = next(i for i, s in enumerate(steps) if "setup-python" in str(s.get("uses")))
        self.assertLess(first, setup)

    def test_the_entry_point_check_installs_what_graph_gate_imports(self):
        step = next(s for s in self.steps("afs-harness-check.yml") if s.get("name") == "New entry points are owned by a slice")
        self.assertLess(step["run"].index("pip install -q jsonschema"), step["run"].index("check_entry_points.py"))
