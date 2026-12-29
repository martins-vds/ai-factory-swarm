"""The one return-ticket rule afs-merge and ticket_guard share (WSL's nit on #429)."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import role_tickets  # noqa: E402


class RoleTicketsTest(unittest.TestCase):
    def test_added_returns_only(self):
        files = [{"filename": ".migration/returns/A.afs-planner.yaml", "status": "added"},
                 {"filename": ".migration/returns/B.afs-planner.yaml", "status": "modified"},
                 {"filename": ".migration/returns/sub/C.yaml", "status": "added"},
                 {"filename": ".migration/plan/x.md", "status": "added"}]
        self.assertEqual(role_tickets.added_returns(files), [".migration/returns/A.afs-planner.yaml"])

    def test_return_issue_in_this_repo(self):
        self.assertEqual(role_tickets.return_issue("role: x\nissue: O/R#15\n", "o/r"), 15)
        self.assertEqual(role_tickets.return_issue('issue: "o/r#9"\n', "o/r"), 9)
        self.assertIsNone(role_tickets.return_issue("issue: other/r#15\n", "o/r"))
        self.assertIsNone(role_tickets.return_issue("ticket: ABR-304\n", "o/r"))

    def test_disposition(self):
        self.assertEqual(role_tickets.disposition({"state": "open", "parent_issue_url": "x"}), "close")
        self.assertEqual(role_tickets.disposition({"state": "open", "parent_issue_url": "x",
                                                   "sub_issues_summary": {"total": 2, "completed": 1}}), "keep")
        self.assertIsNone(role_tickets.disposition({"state": "open"}), "an epic or slice")
        # M7 adopt#83: a top-level ticket a worker ran and delivered is a ticket
        self.assertEqual(role_tickets.disposition({"state": "open", "labels": [{"name": "afs:delivered"}]}), "close")
        self.assertEqual(role_tickets.disposition({"state": "open", "labels": [{"name": "afs:worker:local"}]}),
                         "close")
        self.assertIsNone(role_tickets.disposition({"state": "open", "labels": [{"name": "afs:slice"}]}))
        self.assertEqual(role_tickets.disposition({"state": "open", "labels": [{"name": "afs:delivered"}]},
                                                  "verdict: gaps-remain\n"), "keep")
        self.assertIsNone(role_tickets.disposition({"state": "closed", "parent_issue_url": "x"}))
        self.assertIsNone(role_tickets.disposition(None))


    def test_open_blockers_or_an_unfinished_verdict_keep_it_open(self):
        """M7 (adopt#43): a gaps-remain audit would have closed the acceptance ticket #34, blocked by #47 and #48."""
        issue = {"state": "open", "parent_issue_url": "x"}
        blocked = {**issue, "issue_dependencies_summary": {"blocked_by": 2, "total_blocked_by": 4}}
        self.assertEqual(role_tickets.disposition(blocked), "keep")
        self.assertEqual(role_tickets.disposition({**issue, "issue_dependencies_summary": {"blocked_by": 0}}), "close")
        self.assertEqual(role_tickets.disposition(issue, "role: afs-auditor\nverdict: gaps-remain\n"), "keep")
        self.assertEqual(role_tickets.disposition(issue, "verdict: null\n"), "keep")
        self.assertEqual(role_tickets.disposition(issue, "role: afs-verifier\nverdict: fail\n"), "keep")
        self.assertEqual(role_tickets.disposition(issue, "verdict: complete\n"), "close")
        self.assertEqual(role_tickets.disposition(issue, 'verdict: "pass"\n'), "close")
        self.assertEqual(role_tickets.disposition(issue, "role: afs-planner\n"), "close")


if __name__ == "__main__":
    unittest.main()
