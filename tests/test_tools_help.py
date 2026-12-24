"""Every harness tool answers --help with exit 0 (M7: an Analyst probed `afs-run --help`, got exit 2, took it for a
harness failure and stopped). afs-gh is excluded: it is `gh`, so its --help is gh's."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
EXCLUDED = {"afs-gh"}


def python_tools():
    for p in sorted(TOOLS.iterdir()):
        if not p.is_file() or p.name in EXCLUDED or p.suffix in {".json", ".md", ".yaml", ".txt", ".sh", ".ps1",
                                                                  ".js", ".mjs", ".cjs", ".patch"}:
            continue
        if p.suffix == ".py" or p.read_bytes()[:64].startswith(b"#!/usr/bin/env python"):
            yield p


class ToolsHelp(unittest.TestCase):
    def test_every_tool_answers_help_with_exit_0(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AFS_", "GITHUB_"))}
        with tempfile.TemporaryDirectory() as cwd:
            for tool in python_tools():
                with self.subTest(tool=tool.name):
                    r = subprocess.run([sys.executable, str(tool), "--help"], cwd=cwd, env=env,
                                       capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-400:])


if __name__ == "__main__":
    unittest.main()
