"""tools/gh_logs.py: job logs with colours are read on gh 2.108, and a failed read is never taken for an expired log."""
import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import gh_logs  # noqa: E402

REFUSED = "the response contains terminal escape sequences; pass --allow-escape-sequences to output it anyway"


def fake(*answers):
    """A `gh api` stand-in that answers each call in turn and records the arguments."""
    calls = []

    def run(args):
        calls.append(args)
        code, out, err = answers[min(len(calls), len(answers)) - 1]
        return subprocess.CompletedProcess(args, code, out, err)
    return run, calls


class JobLogTest(unittest.TestCase):
    def test_a_coloured_log_is_read_with_the_flag_gh_asks_for(self):
        run, calls = fake((1, "", REFUSED), (0, "\x1b[32mAFS-TOOL fog_rewalk.py exit=0\x1b[0m\n", ""))
        self.assertIn("AFS-TOOL fog_rewalk.py exit=0", gh_logs.job_log("o/r", 7, run=run))
        self.assertEqual(calls, [["repos/o/r/actions/jobs/7/logs"],
                                 ["--allow-escape-sequences", "repos/o/r/actions/jobs/7/logs"]])

    def test_a_plain_log_needs_no_flag(self):
        run, calls = fake((0, "AFS-TOOL x exit=1\n", ""))
        self.assertEqual(gh_logs.job_log("o/r", 7, run=run), "AFS-TOOL x exit=1\n")
        self.assertEqual(len(calls), 1)

    def test_a_log_github_no_longer_has_is_none(self):
        run, _ = fake((1, "", "gh: Not Found (HTTP 404)"))
        self.assertIsNone(gh_logs.job_log("o/r", 7, run=run))
        run, _ = fake((1, "", "gh: HTTP 410: Gone"))
        self.assertIsNone(gh_logs.job_log("o/r", 7, run=run))

    def test_any_other_failure_raises_rather_than_passing_for_missing_evidence(self):
        run, _ = fake((1, "", "gh: HTTP 403: Resource not accessible by integration"))
        with self.assertRaises(gh_logs.LogError):
            gh_logs.job_log("o/r", 7, run=run)

    def test_a_transient_error_is_retried(self):
        run, calls = fake((1, "", "gh: HTTP 502"), (0, "ok", ""))
        self.assertEqual(gh_logs.job_log("o/r", 7, wait=0, run=run), "ok")
        self.assertEqual(len(calls), 2)

    def test_a_rate_limit_waits_and_a_403_is_not_taken_for_an_expired_log(self):
        run, calls = fake((1, "", "gh: API rate limit exceeded (HTTP 403)"), (0, "log", ""))
        self.assertEqual(gh_logs.job_log("o/r", 7, wait=0, run=run), "log")
        run, _ = fake((1, "", "gh: Must have admin rights to Repository. (HTTP 403)"))
        with self.assertRaises(gh_logs.LogError):
            gh_logs.job_log("o/r", 7, wait=0, run=run)
        self.assertEqual([gh_logs.rate_wait(a) for a in range(6)], [60, 120, 240, 480, 600, 600])
        self.assertEqual(gh_logs.rate_wait(0, reset=1000 + 2100, now=1000), 2105)      # until the reset
        self.assertEqual(gh_logs.rate_wait(0, reset=1000 + 99999, now=1000), 3600)     # at most an hour
        self.assertEqual(gh_logs.rate_wait(3, reset=1010, now=1000), 480)              # never under the ladder
        exhausted = lambda a: subprocess.CompletedProcess(a, 0, '{"resources":{"core":{"remaining":0,"reset":77}}}', "")
        left = lambda a: subprocess.CompletedProcess(a, 0, '{"resources":{"core":{"remaining":9,"reset":77}}}', "")
        self.assertEqual(gh_logs.quota_reset(exhausted), 77)
        self.assertIsNone(gh_logs.quota_reset(left))

    def test_an_old_gh_without_the_flag_falls_back(self):
        run, calls = fake((1, "", REFUSED), (1, "", "unknown flag: --allow-escape-sequences"), (0, "ok", ""))
        self.assertEqual(gh_logs.job_log("o/r", 7, run=run), "ok")
        self.assertEqual(calls[-1], ["repos/o/r/actions/jobs/7/logs"])


class CallersTest(unittest.TestCase):
    """Every tool that reads job logs goes through gh_logs; a plain `gh api …/logs` call is the M7 bug."""

    def test_no_tool_reads_a_job_log_with_plain_gh_api(self):
        tools = pathlib.Path(__file__).resolve().parent.parent / "tools"
        for name in ("harness_coverage.py", "afs-drill", "afs-flaky", "afs-eval"):
            text = (tools / name).read_text()
            self.assertIn("job_log", text, name)
            self.assertNotRegex(text, r"""(?:gh\(|"api",)\s*f?"repos/\{[^}]+\}/actions/jobs/\{job\['id'\]\}/logs""", name)


class LeaseLabelTest(unittest.TestCase):
    def test_a_workers_lease_label_is_one_kind_not_a_path_each(self):
        import harness_coverage
        self.assertTrue(harness_coverage.LEASE.match("afs:lease:desktop-fttofub:20261225T1604Z"))
        self.assertFalse(harness_coverage.LEASE.match("afs:claimed"))


class StackPacksMissingProfileTest(unittest.TestCase):
    def test_a_missing_profile_is_a_message_not_a_traceback(self):
        import subprocess as sp
        tool = pathlib.Path(__file__).resolve().parent.parent / "tools" / "stack_packs.py"
        r = sp.run([sys.executable, str(tool), "--profile", "/no/such/profile.yaml"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("can't read /no/such/profile.yaml", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
