"""afs-mutation removes its work folders however it ends (WSL: stopped runs left 823 MB copies on a tmpfs /tmp)."""
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "afs-mutation"
sys.path.insert(0, str(ROOT / "tools"))
loader = importlib.machinery.SourceFileLoader("afs_mutation_cleanup", str(TOOL))
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_mutation_cleanup", loader))
loader.exec_module(m)


class Cleanup(unittest.TestCase):
    def test_the_coverage_folder_goes_even_when_the_run_fails(self):
        tmp = tempfile.mkdtemp()
        with mock.patch.object(tempfile, "tempdir", tmp), \
                mock.patch.object(m.subprocess, "run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                m.covering_tests(["a.py"], "src", ["tests"])
        self.assertEqual(os.listdir(tmp), [])

    def test_a_stop_exits_through_the_cleanup(self):
        """TERM becomes SystemExit, so the `finally` that removes the shard copies runs."""
        text = TOOL.read_text()
        self.assertIn("signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))", text)
        self.assertIn("finally:\n            # a copy of the project per shard", text)

    def test_term_runs_finally_blocks(self):
        script = ("import signal, sys, time, os\n"
                  "signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))\n"
                  "try:\n    print('ready', flush=True); time.sleep(30)\n"
                  "finally:\n    open(sys.argv[1], 'w').write('cleaned')\n")
        marker = pathlib.Path(tempfile.mkdtemp()) / "m"
        p = subprocess.Popen([sys.executable, "-c", script, str(marker)], stdout=subprocess.PIPE, text=True)
        p.stdout.readline()
        p.terminate()
        p.wait(10)
        self.assertEqual(marker.read_text(), "cleaned")


if __name__ == "__main__":
    unittest.main()
