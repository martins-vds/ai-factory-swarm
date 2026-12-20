"""ADR-0098: every workflow that checks out the pinned source tries the AFS GitHub App first, then the PAT."""
import pathlib
import subprocess
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOWS = ("copilot-setup-steps", "afs-understand", "afs-snapshot")


def steps(name):
    text = (ROOT / "templates/target" / f"{name}.yml").read_text().replace("{{", "{").replace("}}", "}")
    for key in ("python_version", "pip_packages", "rtk_version", "rtk_asset", "rtk_repo", "ua_commit_short",
                "ua_commit", "ua_repo", "copilot_cli_version", "copilot_sdk_version",
                "harness_version", "harness_commit_short", "source_build_outputs"):
        text = text.replace("{" + key + "}", "x")
    text = text.replace("{ua_patch_steps}", "")
    doc = yaml.safe_load(text)
    return [s for job in doc["jobs"].values() for s in job["steps"]]


class SourceToken(unittest.TestCase):
    def test_the_app_token_comes_first_then_the_personal_token(self):
        for name in WORKFLOWS:
            with self.subTest(workflow=name):
                ss = steps(name)
                names = [s.get("name") for s in ss]
                app = names.index("Token for the source from the AFS GitHub App")
                checkout = names.index("Check out source (read-only, pinned)")
                self.assertLess(app, checkout)
                step = ss[app]
                self.assertEqual(step["uses"], "actions/create-github-app-token@v3")
                self.assertTrue(step["continue-on-error"], "an app not installed on the source falls back")
                self.assertEqual(step["with"]["permission-contents"], "read")
                self.assertEqual(step["with"]["repositories"], "${{ steps.lock.outputs.name }}")
                self.assertEqual(ss[checkout]["with"]["token"],
                                 "${{ steps.source-app.outputs.token || secrets.SOURCE_READ_TOKEN || github.token }}")

    def test_the_lock_step_splits_owner_and_name_even_without_a_lock(self):
        for name in WORKFLOWS:
            run = next(s["run"] for s in steps(name) if s.get("id") == "lock")
            line = next(l for l in run.splitlines() if "owner=" in l)
            for lock, owner, repo in (("repo: acme/legacy-app\n", "acme", "legacy-app"), (None, "", "")):
                with self.subTest(workflow=name, lock=bool(lock)):
                    import tempfile
                    d = pathlib.Path(tempfile.mkdtemp())
                    if lock:
                        (d / ".migration").mkdir()
                        (d / ".migration/source.lock").write_text(lock)
                    out = d / "out"
                    r = subprocess.run(["bash", "-e", "-c", line], cwd=d, env={"GITHUB_OUTPUT": str(out), "PATH": "/usr/bin:/bin"},
                                       capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertIn(f"owner={owner}\n", out.read_text())
                    self.assertIn(f"name={repo}\n", out.read_text())

    def test_the_stack_refresh_was_already_app_first(self):
        text = (ROOT / "templates/target/afs-stack-refresh.yml").read_text()
        self.assertIn("steps.app.outputs.token || secrets.AFS_STACK_TOKEN", text)


if __name__ == "__main__":
    unittest.main()
