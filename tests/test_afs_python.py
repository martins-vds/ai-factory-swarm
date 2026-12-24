"""afs_python: a harness tool re-runs itself under the pinned venv when the Python that started it lacks its
modules (M7: dispatched sub-agents didn't inherit the session's PATH, VIRTUAL_ENV or AFS_GRAPHIFY)."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

TOOL = """import sys
sys.path.insert(0, {tools!r})
import afs_python
afs_python.ensure({mods})
print("ran under", sys.executable, sys.argv[1:])
"""


class PinnedPython(unittest.TestCase):
    def run_tool(self, mods, env_extra=None, cwd=None):
        d = pathlib.Path(tempfile.mkdtemp())
        tool = d / "tool.py"
        tool.write_text(TOOL.format(tools=str(ROOT / "tools"), mods=mods))
        env = {k: v for k, v in os.environ.items() if k not in ("AFS_PYTHON", "VIRTUAL_ENV", "AFS_PYTHON_REEXEC")}
        env["HOME"] = str(d)                         # no ~/.afs/venv here
        env.update(env_extra or {})
        return subprocess.run([sys.executable, str(tool), "--flag", "x"], capture_output=True, text=True, env=env,
                              cwd=cwd or d), d

    def pinned(self, d, body):
        py = d / ".afs-local/venv/bin/python"
        py.parent.mkdir(parents=True)
        py.write_text(f"#!/bin/sh\n{body}\n")
        py.chmod(0o755)
        return py

    def test_present_modules_run_as_is(self):
        r, _ = self.run_tool('"json"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ran under", r.stdout)

    def test_a_missing_module_reruns_the_tool_under_the_pinned_venv_with_its_arguments(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.pinned(d, 'echo "pinned python: $@ reexec=$AFS_PYTHON_REEXEC"')
        r, _ = self.run_tool('"afs_no_such_module"', cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pinned python:", r.stdout)
        self.assertIn("tool.py --flag x reexec=1", r.stdout)

    def test_afs_python_comes_first(self):
        d = pathlib.Path(tempfile.mkdtemp())
        explicit = d / "explicit-python"
        explicit.write_text('#!/bin/sh\necho "explicit"\n')
        explicit.chmod(0o755)
        self.pinned(d, 'echo "local venv"')
        r, _ = self.run_tool('"afs_no_such_module"', env_extra={"AFS_PYTHON": str(explicit)}, cwd=d)
        self.assertIn("explicit", r.stdout)

    def test_no_venv_anywhere_says_what_to_run_and_a_second_miss_stops(self):
        r, _ = self.run_tool('"afs_no_such_module"')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no pinned venv was found", r.stderr)
        r, _ = self.run_tool('"afs_no_such_module"', env_extra={"AFS_PYTHON_REEXEC": "1"})
        self.assertIn("rerun afs-session-setup's `python` step", r.stderr)


class SymlinkedVenv(unittest.TestCase):
    """M7: `.afs-local/venv/bin/python` is a symlink to the base interpreter; ensure() resolved it, took it for the
    running Python, and skipped it, so the Auditor's tools never reached the venv's modules."""

    def test_a_venv_whose_python_links_to_the_running_interpreter_is_used(self):
        d = pathlib.Path(tempfile.mkdtemp())
        venv = d / ".afs-local/venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--symlinks", str(venv)], check=True)
        self.assertTrue((venv / "bin/python").is_symlink())
        site = next(venv.glob("lib/python*/site-packages"))
        (site / "afs_only_in_the_venv.py").write_text("VALUE = 1\n")
        tool = d / "tool.py"
        tool.write_text(TOOL.format(tools=str(ROOT / "tools"), mods='"afs_only_in_the_venv"'))
        base = pathlib.Path(sys.executable).resolve()        # the bare interpreter the venv links to
        env = {k: v for k, v in os.environ.items() if k not in ("AFS_PYTHON", "VIRTUAL_ENV", "AFS_PYTHON_REEXEC")}
        env["HOME"] = str(d)
        r = subprocess.run([str(base), str(tool)], capture_output=True, text=True, env=env, cwd=d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"ran under {venv / 'bin/python'}", r.stdout)


if __name__ == "__main__":
    unittest.main()
