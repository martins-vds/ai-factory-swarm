"""tools/afs_fetch.py: a pinned commit is fetched with a time limit and retried (CI's random upstream failures)."""
import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import afs_fetch  # noqa: E402


class FetchTest(unittest.TestCase):
    def runner(self, outcomes):
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw["timeout"]))
            outcome = outcomes.pop(0)
            if outcome == "hang":
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            if outcome == "fail":
                raise subprocess.CalledProcessError(128, cmd)
            return "ok"
        return run, calls

    def test_a_hang_or_a_failure_is_retried_until_it_succeeds(self):
        run, calls = self.runner(["hang", "fail", "ok"])
        slept = []
        self.assertEqual(afs_fetch.shallow_fetch("/d", "o/r", "abc", "--filter=blob:none", run=run,
                                                 sleep=slept.append), "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], (["git", "-C", "/d", "fetch", "-q", "--depth", "1", "--filter=blob:none",
                                     "https://github.com/o/r", "abc"], afs_fetch.TIMEOUT))
        self.assertEqual(slept, [5, 20])

    def test_it_gives_up_with_the_last_error(self):
        run, calls = self.runner(["fail", "fail", "hang"])
        with self.assertRaises(subprocess.TimeoutExpired):
            afs_fetch.shallow_fetch("/d", "o/r", "abc", run=run, sleep=lambda s: None)
        self.assertEqual(len(calls), afs_fetch.ATTEMPTS)

    def test_the_tools_that_fetch_pinned_commits_use_it(self):
        tools = pathlib.Path(__file__).resolve().parent.parent / "tools"
        for name in ("bootstrap.py", "check_lock.py", "vendor_skills.py"):
            text = (tools / name).read_text()
            self.assertIn("shallow_fetch(", text, name)
            self.assertNotIn('"fetch", "-q", "--depth"', text, f"{name} fetches without the time limit and retries")


if __name__ == "__main__":
    unittest.main()
