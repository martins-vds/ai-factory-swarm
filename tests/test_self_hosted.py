"""ADR-0099: an issue labelled afs:worker:self-hosted runs on a self-hosted runner labelled afs-self-hosted."""
import os
import pathlib
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates/target/afs-self-hosted.yml"


def workflow():
    text = TEMPLATE.read_text().format(harness_version="0", harness_commit_short="x", python_version="3.12",
                                       copilot_cli_version="1.0.105")
    return yaml.safe_load(text)


def step(name):
    return next(s for s in workflow()["jobs"]["session"]["steps"] if s.get("name") == name)


def run_step(name, env):
    d = pathlib.Path(tempfile.mkdtemp())
    genv = d / "env"
    genv.write_text("")
    full = {"PATH": "/usr/bin:/bin", "GITHUB_ENV": str(genv), "RUNNER_TEMP": str(d), **env}
    r = subprocess.run(["bash", "-e", "-c", step(name)["run"]], env=full, capture_output=True, text=True)
    return r, dict(l.split("=", 1) for l in genv.read_text().splitlines() if "=" in l)


class Trigger(unittest.TestCase):
    def test_the_label_starts_a_job_on_the_self_hosted_runner(self):
        doc = workflow()
        job = doc["jobs"]["session"]
        self.assertEqual(doc[True]["issues"]["types"], ["labeled"])
        self.assertIn("github.event.label.name == 'afs:worker:self-hosted'", job["if"])
        self.assertEqual(job["runs-on"], ["self-hosted", "afs-self-hosted"])
        self.assertIn("issue", doc[True]["workflow_dispatch"]["inputs"], "run again by hand")
        self.assertNotIn("concurrency", doc, "a workflow-level group queues every label event behind the job")
        self.assertEqual(job["concurrency"]["group"], "afs-self-hosted-${{ github.event.issue.number || inputs.issue }}")
        self.assertFalse(job["concurrency"]["cancel-in-progress"])

    def test_the_job_runs_the_pinned_worker_for_its_one_issue(self):
        run = step("Work the ticket")["run"]
        self.assertIn(".migration/harness/tools/afs-worker once", run)
        self.assertIn("--label afs:worker:self-hosted --issue \"$ISSUE\"", run)
        self.assertIn("@github/copilot@1.0.105", step("Copilot CLI 1.0.105")["run"], "pinned like the cloud agent")


class CopilotCredential(unittest.TestCase):
    """COPILOT_GITHUB_TOKEN, GH_TOKEN or GITHUB_TOKEN, from a secret or the runner's own environment."""

    def test_the_secret_wins_then_the_runners_variables_in_copilots_order(self):
        for env, want in (({"SECRET": "github_pat_s", "GH_TOKEN": "github_pat_g"}, "github_pat_s"),
                          ({"COPILOT_GITHUB_TOKEN": "github_pat_c", "GH_TOKEN": "github_pat_g"}, "github_pat_c"),
                          ({"GH_TOKEN": "github_pat_g", "GITHUB_TOKEN": "github_pat_h"}, "github_pat_g"),
                          ({"GITHUB_TOKEN": "github_pat_h"}, "github_pat_h")):
            with self.subTest(env=sorted(env)):
                r, out = run_step("Copilot CLI credential", env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(out["COPILOT_GITHUB_TOKEN"], want)
                self.assertIn(f"::add-mask::{want}", r.stdout)

    def test_without_a_token_the_runners_own_sign_in_is_used(self):
        """WSL's runner: no token anywhere, but the runner user is signed in to Copilot CLI."""
        r, out = run_step("Copilot CLI credential", {})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("COPILOT_GITHUB_TOKEN", out)
        self.assertIn("runner user's Copilot CLI sign-in", r.stdout)

    def test_a_classic_token_fails_clearly(self):
        r, _ = run_step("Copilot CLI credential", {"SECRET": "ghp_classic"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("Classic token", r.stdout)


class GitHubCredential(unittest.TestCase):
    """The AFS GitHub App first, then AFS_WORKER_TOKEN, then the workflow's own token (pushes start no CI)."""

    def test_app_then_personal_token_then_own_token(self):
        for env, want, warns in (({"APP": "a", "PAT": "p", "OWN": "o"}, "a", None),
                                 ({"APP": "", "PAT": "p", "OWN": "o"}, "p", "AFS_WORKER_TOKEN is the fallback"),
                                 ({"APP": "", "PAT": "", "OWN": "o"}, "o", "start no CI")):
            with self.subTest(want=want):
                r, out = run_step("GitHub credential for the worker", env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("GH_TOKEN", out, "Copilot reads GH_TOKEN before its own sign-in")
                hosts = pathlib.Path(out["GH_CONFIG_DIR"], "hosts.yml").read_text()
                self.assertIn(f"oauth_token: {want}\n", hosts)
                self.assertEqual(oct(pathlib.Path(out["GH_CONFIG_DIR"], "hosts.yml").stat().st_mode)[-3:], "600")
                if warns:
                    self.assertIn(warns, r.stdout)
                cfg = pathlib.Path(out["GIT_CONFIG_GLOBAL"]).read_text()
                self.assertIn("helper = !gh auth git-credential", cfg, "git uses gh, for this job only")

    def test_an_app_that_gives_no_token_says_so(self):
        """DR-05: the installation lacked Issues; the job fell back to its own token without a word."""
        r, _ = run_step("GitHub credential for the worker", {"APP": "", "APP_SET": "true", "PAT": "", "OWN": "o"})
        self.assertIn("The AFS GitHub App gave no token", r.stdout)
        self.assertIn("Issues", r.stdout)

    def test_the_app_token_step_falls_through_when_the_app_cant_help(self):
        app = step("Token from the AFS GitHub App")
        self.assertTrue(app["continue-on-error"])
        for perm in ("contents", "issues", "pull-requests", "workflows"):
            self.assertEqual(app["with"][f"permission-{perm}"], "write")


class Installed(unittest.TestCase):
    def test_bootstrap_installs_the_workflow_and_the_worker(self):
        text = (ROOT / "tools/bootstrap.py").read_text()
        self.assertIn('"afs-self-hosted.yml"', text)
        import sys as _sys
        _sys.path.insert(0, str(ROOT / "tools"))
        import bootstrap
        self.assertIn("afs-worker", bootstrap.HARNESS_TOOLS)


if __name__ == "__main__":
    unittest.main()


class CopilotPinTest(unittest.TestCase):
    """Runner drills: the job installed Copilot CLI 1.0.105 and ran 1.0.129 from the runner user's cache."""

    def test_auto_update_is_off_for_the_job_and_the_version_is_checked(self):
        import re as _re
        text = (ROOT / "templates/target/afs-self-hosted.yml").read_text()
        job_env = text.split("    env:\n", 1)[1].split("    steps:", 1)[0]
        self.assertIn('COPILOT_AUTO_UPDATE: "false"', job_env)
        self.assertRegex(text, _re.compile(r'case "\$v" in \*" \{copilot_cli_version\}"\*\) ;;'))
        self.assertIn("exit 1;; esac", text.split("Copilot CLI {copilot_cli_version}", 1)[1].split("- name:", 1)[0])
