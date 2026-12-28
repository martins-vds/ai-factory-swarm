"""afs-where and afs-gates: route by what this machine can run (ADR-0110; M7: amd64-only SQL Server on an ARM
machine stopped the write slice's local session)."""
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("afs_where", str(ROOT / "tools/afs-where"))
aw = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_where", loader))
loader.exec_module(aw)
DOWN = {"AFS_LOCAL_SERVICES": "unavailable", "AFS_LOCAL_SERVICES_REASON": "db: no linux/arm64 build"}


class Where(unittest.TestCase):
    def test_roles_that_run_no_tests_stay_local(self):
        for role in ("afs-analyst", "planner", "afs-auditor", "afs-program-orchestrator"):
            self.assertEqual(aw.where(role, DOWN)[0], "local", role)

    def test_test_running_roles_go_to_the_cloud_only_when_services_cant_run_here(self):
        for role in ("afs-characterizer", "afs-migrator", "afs-specialist-migrator", "verifier"):
            place, why = aw.where(role, DOWN)
            self.assertEqual(place, "cloud", role)
            self.assertIn("db: no linux/arm64 build", why)
            self.assertEqual(aw.where(role, {"AFS_LOCAL_SERVICES": "ok"})[0], "local")
            self.assertEqual(aw.where(role, {})[0], "local")


class WhereByHand(unittest.TestCase):
    """WSL (adopt ABW-303): asked by hand outside a session, afs-where said `local` for a Migrator on an ARM machine
    whose SQL Server image can't run there. Now it runs the orchestrator's check itself."""

    def test_unset_means_it_checks_this_machine(self):
        from unittest import mock
        with mock.patch.object(aw, "probe", return_value=("unavailable", "db: no linux/arm64 build")):
            place, why = aw.where("afs-migrator", {})
        self.assertEqual(place, "cloud")
        self.assertIn("db: no linux/arm64 build", why)
        with mock.patch.object(aw, "probe", return_value=("ok", "the test services' images run on this machine")):
            self.assertEqual(aw.where("afs-migrator", {}), ("local", "checked here: the test services' images run on "
                                                                   "this machine"))
        with mock.patch.object(aw, "probe", side_effect=AssertionError("a session's answer needs no probe")):
            self.assertEqual(aw.where("afs-migrator", {"AFS_LOCAL_SERVICES": "ok"})[0], "local")
            self.assertEqual(aw.where("afs-auditor", {})[0], "local")

    def test_the_probe_without_a_profile_or_docker(self):
        from unittest import mock
        d = tempfile.mkdtemp()
        self.assertEqual(aw.probe(d)[0], "ok")
        (pathlib.Path(d) / ".migration").mkdir()
        (pathlib.Path(d) / ".migration/profile.yaml").write_text("{}")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(aw.probe(d), ("unavailable", "docker isn't on the PATH"))


class GatesSkip(unittest.TestCase):
    def run_gates(self, env_extra):
        d = pathlib.Path(tempfile.mkdtemp())
        (d / ".migration").mkdir()
        (d / ".migration/profile.yaml").write_text(
            "gates:\n  build: ['true']\n  tests: ['false']\n  spec: ['false']\n")
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "AFS_LOCAL_SERVICES")}
        env.update(env_extra, AFS_TICKET="t")
        tools = d / "tools"
        tools.mkdir()
        for f in ("afs-gates", "afs-run", "afs_trace.py"):
            (tools / f).write_bytes((ROOT / "tools" / f).read_bytes())
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-gates"), "--only", "build,tests,spec"],
                              cwd=d, env=env, capture_output=True, text=True)

    def test_service_gates_are_skipped_and_said_so_when_services_cant_run_here(self):
        r = self.run_gates(DOWN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("tests skipped: it needs the test services", r.stdout)
        self.assertIn("AFS-RESULT gate=gates ran=1 failed=0 skipped=tests,spec", r.stdout)

    def test_otherwise_they_run_and_fail(self):
        r = self.run_gates({})
        self.assertEqual(r.returncode, 1)
        self.assertIn("failing=tests-0,spec-0", r.stdout)

    def test_ci_never_skips(self):
        r = self.run_gates({**DOWN, "GITHUB_ACTIONS": "true"})
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
