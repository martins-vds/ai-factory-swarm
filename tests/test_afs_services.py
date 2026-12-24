"""tools/afs-services: compose lint, health parsing, env export, and the no-services notice."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools/afs-services"
loader = importlib.machinery.SourceFileLoader("afs_services", str(TOOL))
spec = importlib.util.spec_from_loader("afs_services", loader)
svc = importlib.util.module_from_spec(spec)
loader.exec_module(svc)

COMPOSE = """services:
  db:
    image: postgres:17
    healthcheck: {test: ["CMD", "pg_isready"], interval: 5s}
  mq:
    image: rabbitmq:4
"""


class LintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "compose.yaml").write_text(COMPOSE)

    def tearDown(self):
        self.tmp.cleanup()

    def test_healthy_definition_passes(self):
        self.assertEqual(svc.lint({"compose": "compose.yaml", "test": ["db"]}, self.root), [])

    def test_missing_file(self):
        errors = svc.lint({"compose": "nope.yaml", "test": ["db"]}, self.root)
        self.assertIn("does not exist", errors[0])

    def test_undefined_service(self):
        errors = svc.lint({"compose": "compose.yaml", "test": ["cache"]}, self.root)
        self.assertIn("does not define", errors[0])

    def test_service_without_healthcheck(self):
        errors = svc.lint({"compose": "compose.yaml", "test": ["db", "mq"]}, self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("'mq' needs a healthcheck", errors[0])


class CheckTest(unittest.TestCase):
    services = {"compose": "compose.yaml", "test": ["db", "mq"]}

    def ps(self, out, rc=0):
        return mock.patch.object(svc.subprocess, "run",
                                 return_value=subprocess.CompletedProcess([], rc, stdout=out, stderr="boom"))

    def test_all_healthy_ndjson(self):
        out = "\n".join(json.dumps(r) for r in [{"Service": "db", "State": "running", "Health": "healthy"},
                                                 {"Service": "mq", "State": "running", "Health": "healthy"}])
        with self.ps(out):
            self.assertEqual(svc.check(self.services, pathlib.Path(".")), 0)

    def test_array_format_and_unhealthy(self):
        out = json.dumps([{"Service": "db", "State": "running", "Health": "starting"}])
        with self.ps(out), mock.patch("sys.stderr") as err:
            self.assertEqual(svc.check(self.services, pathlib.Path(".")), 1)
        written = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("db: running starting", written)
        self.assertIn("mq: not started", written)

    def test_compose_failure_is_down(self):
        with self.ps("", rc=1):
            self.assertEqual(svc.check(self.services, pathlib.Path(".")), 1)


class PlatformTest(unittest.TestCase):
    """M7: SQL Server 2022's image is amd64-only; on an ARM machine `db` exited with an `exec format error` in its
    log, and every check said only `db: exited`."""
    services = {"compose": "compose.yaml", "test": ["db"]}
    MSSQL = {"manifests": [{"platform": {"architecture": "amd64", "os": "linux"}},
                           {"platform": {"architecture": "unknown", "os": "unknown"}}]}

    def docker(self, arch="arm64", manifest=None, service=None, ps=None, manifest_rc=0, verbose=None):
        service = service or {"image": "mcr.microsoft.com/mssql/server:2022-latest"}

        def run(cmd, *a, **k):
            joined = " ".join(cmd)
            if cmd[:2] == ["docker", "version"]:
                out, rc = arch, 0
            elif "manifest inspect -v" in joined and verbose is not None:
                out, rc = json.dumps(verbose), 0
            elif "manifest inspect" in joined:
                out, rc = json.dumps(manifest or self.MSSQL), manifest_rc
            elif " config " in f" {joined} ":
                out, rc = json.dumps({"services": {"db": service}}), 0
            elif " ps " in f" {joined} ":
                out, rc = ps or "", 0
            else:
                out, rc = "", 0
            return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")
        return mock.patch.object(svc.subprocess, "run", side_effect=run)

    def test_an_image_without_this_machines_architecture_is_named_with_where_to_run(self):
        with self.docker():
            problems = svc.platform_problems(self.services, pathlib.Path("."))
        self.assertEqual(len(problems), 1)
        self.assertIn("db: image mcr.microsoft.com/mssql/server:2022-latest has no linux/arm64 build "
                      "(it has linux/amd64)", problems[0])
        self.assertIn("the Copilot cloud agent", problems[0])

    def test_a_single_arch_image_without_a_manifest_list_is_caught(self):
        # M7 write slice: 2022-CU16-ubuntu-22.04 is one manifest, no list; the check said "OK" and `up` failed late
        single = {"schemaVersion": 2, "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
                  "config": {"digest": "sha256:x"}, "layers": []}
        verbose = {"Ref": "mcr.microsoft.com/mssql/server:2022-CU16-ubuntu-22.04",
                   "Descriptor": {"platform": {"architecture": "amd64", "os": "linux"}}}
        with self.docker(manifest=single, verbose=verbose):
            problems = svc.platform_problems(self.services, pathlib.Path("."))
        self.assertEqual(len(problems), 1)
        self.assertIn("has no linux/arm64 build (it has linux/amd64)", problems[0])
        with self.docker(arch="x86_64", manifest=single, verbose=verbose):
            self.assertEqual(svc.platform_problems(self.services, pathlib.Path(".")), [])

    def test_a_matching_image_a_chosen_platform_a_build_or_an_unreadable_manifest_makes_no_claim(self):
        with self.docker(arch="x86_64"):
            self.assertEqual(svc.platform_problems(self.services, pathlib.Path(".")), [])
        for service in ({"image": "mssql", "platform": "linux/amd64"}, {"build": "."}):
            with self.docker(service=service):
                self.assertEqual(svc.platform_problems(self.services, pathlib.Path(".")), [])
        with self.docker(manifest_rc=1):
            self.assertEqual(svc.platform_problems(self.services, pathlib.Path(".")), [])

    def test_up_stops_before_compose_and_check_explains_an_exited_service(self):
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "compose.yaml").write_text(
                "services:\n  db:\n    image: mssql\n    healthcheck: {test: [CMD, x]}\n")
            with self.docker() as run, mock.patch("sys.stderr"):
                self.assertEqual(svc.up(self.services, pathlib.Path(d), 10), 1)
            self.assertFalse(any(" up " in " ".join(c.args[0]) for c in run.call_args_list))
        ps = json.dumps({"Service": "db", "State": "exited", "Health": ""})
        with self.docker(ps=ps), mock.patch("sys.stderr") as err:
            self.assertEqual(svc.check(self.services, pathlib.Path(".")), 1)
        written = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("db: exited", written)
        self.assertIn("has no linux/arm64 build", written)


class RoleTest(unittest.TestCase):
    """M7: the Program Orchestrator stopped acceptance because SQL Server (amd64-only) couldn't start on an ARM
    operator machine, though acceptance runs no tests locally."""

    def run_cli(self, *args):
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "profile.yaml").write_text("services:\n  compose: compose.yaml\n  test: [db]\n")
            out = json.dumps({"Service": "db", "State": "exited", "Health": ""})
            with mock.patch.object(svc.subprocess, "run",
                                   return_value=subprocess.CompletedProcess([], 0, stdout=out, stderr="")), \
                    mock.patch("sys.stdout") as so, mock.patch("sys.stderr"):
                rc = svc.main(["check", "--profile", str(pathlib.Path(d, "profile.yaml")), "--root", d, *args])
            return rc, "".join(c.args[0] for c in so.write.call_args_list)

    def test_a_role_that_runs_no_tests_gets_a_notice_and_one_that_does_still_fails(self):
        for role in ("afs-program-orchestrator", "afs-planner", "afs-analyst", "afs-auditor"):
            rc, out = self.run_cli("--role", role)
            self.assertEqual(rc, 0, role)
            self.assertIn("runs no tests in this session", out)
        for args in (("--role", "afs-migrator"), ("--role", "afs-characterizer"), ()):
            self.assertEqual(self.run_cli(*args)[0], 1, args)


class EnvAndCliTest(unittest.TestCase):
    def test_env_goes_to_github_env(self):
        with tempfile.NamedTemporaryFile("r+", delete=False) as f:
            path = f.name
        try:
            with mock.patch.dict(os.environ, {"GITHUB_ENV": path}):
                svc.export_env({"env": {"POSTGRES_HOST": "localhost"}})
            self.assertEqual(pathlib.Path(path).read_text(), "POSTGRES_HOST=localhost\n")
        finally:
            os.unlink(path)

    def test_no_services_is_a_notice(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "profile.yaml"
            p.write_text("harness_version: 0.2.0\n")
            r = subprocess.run([sys.executable, str(TOOL), "check", "--profile", str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("No `services`", r.stdout)

    def test_lint_cli_fails_on_missing_compose(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "profile.yaml"
            p.write_text("services: {compose: compose.yaml, test: [db]}\n")
            r = subprocess.run([sys.executable, str(TOOL), "lint", "--profile", str(p), "--root", d],
                               capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not exist", r.stderr)


if __name__ == "__main__":
    unittest.main()
