"""afs-flaky (ADR-0070): flaky runs from agent sessions and CI re-runs become one ticket per test."""
import importlib.machinery
import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("afs_flaky", str(ROOT / "tools/afs-flaky"))
spec = importlib.util.spec_from_loader("afs_flaky", loader)
fl = importlib.util.module_from_spec(spec)
loader.exec_module(fl)

RECORD = """# Flaky runs: LL-03

Written by afs-run (ADR-0070): ...

## `pytest -q`
- failed: 2026-11-22T14:10:00+00:00 (exit 1, log `.migration/runs/LL-03/x.log`)
- passed: 2026-11-22T14:12:00+00:00, same code (tree `abc123def456`)
- tests that failed: `tests/fees/test_views.py::test_browser_pay`, `tests/fees/test_views.py::test_alert`
"""


class FakeGitHub:
    def __init__(self, issues=(), comments=None):
        self.issues = list(issues)
        self.comments = comments or {}
        self.calls = []

    def __call__(self, path, method="GET", body=None):
        self.calls.append((method, path, body))
        if path.startswith("repos/o/t/actions/runs?"):
            return {"workflow_runs": [
                {"id": 7, "name": "AFS harness check", "run_attempt": 2, "conclusion": "success",
                 "head_sha": "f00dfeed1234", "html_url": "https://x/runs/7"},
                {"id": 8, "name": "AFS harness check", "run_attempt": 1, "conclusion": "failure", "head_sha": "b"}]}
        if path == "repos/o/t/actions/runs/7/attempts/2/jobs":
            return {"jobs": [{"id": 72, "name": "Gates", "conclusion": "success"}]}
        if path == "repos/o/t/actions/runs/7/attempts/1/jobs":
            return {"jobs": [{"id": 71, "name": "Gates", "conclusion": "failure", "html_url": "https://x/jobs/71"},
                             {"id": 70, "name": "Lint", "conclusion": "failure"}]}
        if path == "repos/o/t/actions/jobs/71/logs":
            return "2026-11-22T10:00:00Z FAILED tests/fees/test_views.py::test_browser_pay - Timeout\n"
        if path.startswith("repos/o/t/issues?"):
            return self.issues
        if path.startswith("repos/o/t/issues/") and path.endswith("comments?per_page=100"):
            return self.comments.get(int(path.split("/")[4]), [])
        if method == "POST" and path == "repos/o/t/issues":
            return {"number": 99, "body": body["body"]}
        return {}


class FlakyTest(unittest.TestCase):
    def test_records_name_each_failing_test(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "LL-03.md").write_text(RECORD)
            got = fl.records(d)
        self.assertEqual([g["id"] for g in got], ["tests/fees/test_views.py::test_browser_pay",
                                                  "tests/fees/test_views.py::test_alert"])
        self.assertIn("ticket LL-03: `pytest -q` failed 2026-11-22T14:10:00+00:00", got[0]["evidence"])

    def test_a_job_that_failed_then_passed_on_a_rerun_is_flaky_and_one_that_stayed_red_is_not(self):
        got = fl.ci_flakes("o/t", 7, call=FakeGitHub())
        self.assertEqual([g["id"] for g in got], ["tests/fees/test_views.py::test_browser_pay"])
        self.assertIn("AFS harness check › Gates on `f00dfee`: failed on attempt 1", got[0]["evidence"])

    def test_a_dotnet_failure_names_its_test(self):
        log = ("2026-12-26T10:00:00.1Z   Failed BookCatalog.Functions.Tests.BooksHttpTests.GetBook_MissingId_Returns404WithEmptyBody [4 s]\n"
               "2026-12-26T10:00:00.2Z   Error Message:\n"
               "2026-12-26T10:00:01.0Z   Failed BookCatalog.Tests.T.Theory(x: 1) [12 ms]\n"
               "2026-12-26T10:00:02.0Z Failed!  - Failed:     1, Passed:   120, Skipped: 0\n")
        gh = FakeGitHub()
        got = fl.ci_flakes("o/t", 7, call=gh, read_log=lambda r, j: log if j == 71 else "")
        self.assertEqual([g["id"] for g in got],
                         ["BookCatalog.Functions.Tests.BooksHttpTests.GetBook_MissingId_Returns404WithEmptyBody",
                          "BookCatalog.Tests.T.Theory(x: 1)"])

    def test_a_failure_without_a_failed_test_is_not_a_test_flake(self):
        # M7 adopt#95: the ruling gate failed, a comment was posted, and the re-run passed: outside state, not a test
        log = "2026-12-29T10:00:00Z ruling #39 is closed but carries no ruling comment\n##[error]Process completed\n"
        got = fl.ci_flakes("o/t", 7, call=FakeGitHub(), read_log=lambda r, j: log)
        self.assertEqual(got, [])
        unreadable = lambda r, j: (_ for _ in ()).throw(RuntimeError("HTTP 500"))
        got = fl.ci_flakes("o/t", 7, call=FakeGitHub(), read_log=unreadable)
        self.assertTrue(all(g["id"].startswith("job: ") for g in got) and got)    # no evidence either way: kept

    def test_runs_are_read_past_the_first_page(self):
        class Paged(FakeGitHub):
            def __call__(self, path, method="GET", body=None):
                if path.startswith("repos/o/t/actions/runs?"):
                    if "&page=1&" in path:
                        self.calls.append((method, path, body))
                        return {"workflow_runs": [{"id": 1000 + i, "name": "x", "run_attempt": 1, "conclusion": "success",
                                                   "head_sha": "a"} for i in range(100)]}
                    return super().__call__(path.replace("&page=2", ""), method, body)
                return super().__call__(path, method, body)
        gh = Paged()
        got = fl.ci_flakes("o/t", 7, call=gh)
        self.assertEqual([g["id"] for g in got], ["tests/fees/test_views.py::test_browser_pay"])
        self.assertEqual(sum("actions/runs?" in c[1] for c in gh.calls), 2)

    def test_one_issue_per_test_and_evidence_is_never_repeated(self):
        flakes = [{"id": "t::a", "source": "CI re-run", "evidence": "run 7"},
                  {"id": "t::b", "source": "CI re-run", "evidence": "run 7"}]
        existing = {"number": 5, "body": fl.marker("t::a") + "\n- run 6"}
        gh = FakeGitHub(issues=[existing], comments={5: [{"body": "Flaky again:\n- run 7"}]})
        self.assertEqual(fl.tickets("o/t", flakes, call=gh), ["open: t::b"])     # t::a already has run 7
        opened = [b for m, p, b in gh.calls if m == "POST" and p == "repos/o/t/issues"]
        self.assertEqual(opened[0]["labels"], ["afs-flaky"])
        self.assertIn("Fix the test, not the retry", opened[0]["body"])
        gh2 = FakeGitHub(issues=[existing])
        self.assertEqual(fl.tickets("o/t", flakes[:1], call=gh2), ["comment #5: t::a"])
        self.assertEqual(fl.tickets("o/t", flakes, dry_run=True, call=FakeGitHub()), ["open: t::a", "open: t::b"])
        # WSL: a dry run after a live one printed "open" for both; it reads the issues and only skips the writes
        dry = FakeGitHub(issues=[existing], comments={5: [{"body": "Flaky again:\n- run 7"}]})
        self.assertEqual(fl.tickets("o/t", flakes, dry_run=True, call=dry), ["open: t::b"])
        self.assertFalse([c for c in dry.calls if c[0] == "POST"])

    def test_the_ticket_carries_the_failed_output_and_says_to_repeat(self):
        # M7 adopt#94: the session ran the test once, it passed, and it gave up for want of the SQL error
        log = ("2026-12-26T10:00:00.1Z   Failed BookCatalog.Tests.T.Theory(x: 1) [12 ms]\n"
               "2026-12-26T10:00:00.2Z   Error Message:\n"
               "2026-12-26T10:00:00.3Z    Microsoft.Data.SqlClient.SqlException : Login failed for user 'sa'.\n")
        got = fl.ci_flakes("o/t", 7, call=FakeGitHub(), read_log=lambda r, j: log if j == 71 else "")
        self.assertIn("SqlException : Login failed", got[0]["excerpt"])
        self.assertFalse(got[0]["excerpt"].startswith("2026"), "timestamps are dropped")
        body = fl.issue_body(got[0])
        self.assertIn("~~~text\n  Failed BookCatalog.Tests.T.Theory(x: 1)", body)
        self.assertIn("Reproduce by repeating", body)
        self.assertNotIn("failed attempt's output", fl.issue_body({"id": "X", "evidence": "run 1"}))

    def test_the_hint_isnt_only_for_browsers(self):
        body = fl.issue_body({"id": "X.Tests.T", "evidence": "run 1"})
        self.assertIn("poll until it's ready", body)
        self.assertIn("Playwright", body)

    def test_the_same_test_from_a_record_and_from_ci_is_one_issue(self):
        flakes = [{"id": "t::a", "source": "agent", "evidence": "LL-03"}, {"id": "t::a", "source": "CI", "evidence": "run 7"}]
        self.assertEqual(fl.tickets("o/t", flakes, dry_run=True, call=FakeGitHub()), ["open: t::a", "comment #None: t::a"])
