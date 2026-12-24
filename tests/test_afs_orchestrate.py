"""afs-orchestrate: the Program Orchestrator starts with a session's tools, like any other session (ADR-0106)."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

# A stand-in for afs-session-setup: puts an `rtk` in HOME/bin and writes the path file, as the real rtk step does.
FAKE_SETUP = r'''#!/usr/bin/env python3
import os, pathlib, sys
a = sys.argv[1:]
home = pathlib.Path(a[a.index("--home") + 1])
if os.environ.get("FAKE_SETUP_FAIL"):
    sys.exit(1)
open(os.environ["SETUP_LOG"] + ".isolate", "a").write(a[a.index("--isolate") + 1] + "\n")
if a[0] == "down":
    open(os.environ["SETUP_LOG"], "a").write("down\n")
    sys.exit(0)
(home / "bin").mkdir(parents=True, exist_ok=True)
rtk = home / "bin/rtk"
rtk.write_text("#!/bin/sh\necho rtk\n"); rtk.chmod(0o755)
pathlib.Path(a[a.index("--path-file") + 1]).write_text(str(home / "bin") + "\n")
pathlib.Path(a[a.index("--env-file") + 1]).write_text("AFS_SESSION=orchestrator\n")
open(os.environ["SETUP_LOG"], "a").write(" ".join(a[:a.index("--root")]) + "\n")
'''

FAKE_COPILOT = '#!/bin/sh\necho "copilot $* rtk=$(command -v rtk) session=$AFS_SESSION"\n'


class Orchestrate(unittest.TestCase):
    def target(self):
        d = pathlib.Path(tempfile.mkdtemp())
        tools = d / ".migration/harness/tools"
        tools.mkdir(parents=True)
        for f in ("afs-orchestrate", "afs_trace.py"):
            shutil.copy(ROOT / "tools" / f, tools / f)
        (tools / "afs-session-setup").write_text(FAKE_SETUP)
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        bin_ = d / "opbin"
        bin_.mkdir()
        (bin_ / "copilot").write_text(FAKE_COPILOT)
        (bin_ / "copilot").chmod(0o755)
        return d, bin_

    def run_it(self, d, bin_, *args, **env_extra):
        env = dict(os.environ, PATH=f"{bin_}:/usr/bin:/bin", SETUP_LOG=str(d / "setup.log"), **env_extra)
        env.pop("GITHUB_ACTIONS", None)
        return subprocess.run([sys.executable, ".migration/harness/tools/afs-orchestrate", *args], cwd=d,
                              capture_output=True, text=True, env=env, timeout=60)

    def test_sets_up_rtk_and_python_in_the_clone_then_starts_the_orchestrator_with_them(self):
        d, bin_ = self.target()
        r = self.run_it(d, bin_)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # M7: the test services too, as the session's own compose project, stopped when the session ends
        self.assertEqual((d / "setup.log").read_text().splitlines(),
                         ["source rtk python runtimes tools", "services", "graphify", "down"])
        self.assertEqual(set((d / "setup.log.isolate").read_text().split()), {"orchestrator"})
        self.assertIn(f"copilot --agent=afs-program-orchestrator rtk={d.resolve()}/.afs-local/bin/rtk "
                      "session=orchestrator", r.stdout)
        self.assertIn(".afs-local/", (d / ".git/info/exclude").read_text())

    def test_services_that_cant_run_here_are_skipped_and_the_session_is_told(self):
        # ADR-0110 (M7): amd64-only SQL Server on an ARM machine; route the roles that need it to the cloud agent
        d, bin_ = self.target()
        (d / ".migration/profile.yaml").write_text("services: {compose: compose.yaml, test: [db]}\n")
        (bin_ / "docker").write_text("#!/bin/sh\nexit 0\n")
        (bin_ / "docker").chmod(0o755)
        (bin_ / "copilot").write_text('#!/bin/sh\necho "copilot services=$AFS_LOCAL_SERVICES why=$AFS_LOCAL_SERVICES_REASON"\n')
        tools = d / ".migration/harness/tools"
        (tools / "afs-services").write_text("import sys\nprint('services UNSUPPORTED here: db: image mssql has no "
                                           "linux/arm64 build', file=sys.stderr)\nsys.exit(1)\n")
        r = self.run_it(d, bin_)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((d / "setup.log").read_text().splitlines(),
                         ["source rtk python runtimes tools", "graphify"])        # no services, no down
        self.assertIn("copilot services=unavailable why=services UNSUPPORTED here: db: image mssql has no "
                      "linux/arm64 build", r.stdout)
        (tools / "afs-services").write_text("print('services platforms OK: db')\n")
        (d / "setup.log").unlink()
        r = self.run_it(d, bin_)
        self.assertEqual((d / "setup.log").read_text().splitlines(),
                         ["source rtk python runtimes tools", "services", "graphify", "down"])
        self.assertIn("copilot services=ok", r.stdout)

    def test_arguments_after_the_separator_go_to_copilot(self):
        d, bin_ = self.target()
        r = self.run_it(d, bin_, "--", "--agent=afs-program-orchestrator", "-p", "plan")
        self.assertIn("copilot --agent=afs-program-orchestrator -p plan", r.stdout)

    def test_a_failed_setup_never_starts_the_orchestrator(self):
        d, bin_ = self.target()
        r = self.run_it(d, bin_, FAKE_SETUP_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("copilot --agent", r.stdout)
        self.assertIn("every tool call would be denied", r.stderr)

    def test_outside_a_target_clone_it_says_so(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(ROOT / "tools/afs-orchestrate")], cwd=d, capture_output=True,
                               text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("run it from the target clone", r.stderr)


if __name__ == "__main__":
    unittest.main()
