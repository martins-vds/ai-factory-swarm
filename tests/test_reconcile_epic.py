"""ADR-0049: the reconciliation file is generated from the check's own evidence rules, then reviewed."""
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import reconcile_epic as re_  # noqa: E402
import ticket_guard as tg  # noqa: E402


class ReconcileEpicTest(unittest.TestCase):
    def setUp(self):
        self.saved = (tg.gh, tg._issue_pull_references, tg.descendants)
        pulls = {11: {"merged_at": "x"}, 12: {"merged_at": None}}
        files = {11: [{"filename": ".migration/returns/LL-01.afs-migrator.yaml", "status": "added"},
                      {"filename": "src/a.py", "status": "added"}]}

        def gh(path, *a, **k):
            if "/files" in path:
                return files.get(int(path.split("/pulls/")[1].split("/")[0]), [])
            return pulls.get(int(path.rsplit("/", 1)[1]))
        tg.gh = gh
        tg._issue_pull_references = lambda repo, n: [11, 12] if n == 1 else []
        tg.descendants = lambda repo, epic, gh=None: {
            1: {"state": "closed", "state_reason": "completed"},
            2: {"state": "open"},
            3: {"state": "closed", "state_reason": "not_planned"}}

    def tearDown(self):
        tg.gh, tg._issue_pull_references, tg.descendants = self.saved

    def test_a_proven_completed_issue_needs_no_review(self):
        entry, needs = re_.disposition("o/t", 1, {"state": "closed", "state_reason": "completed"},
                                       prove=lambda *a, **k: [])
        self.assertFalse(needs)
        self.assertEqual(entry, {"number": 1, "disposition": "completed", "pull_requests": [11],
                                 "returns": [".migration/returns/LL-01.afs-migrator.yaml"]})

    def test_what_the_check_rejects_is_written_for_review_with_the_checks_reason(self):
        entry, needs = re_.disposition("o/t", 1, {"state": "closed", "state_reason": "completed"},
                                       prove=lambda *a, **k: ["no cited landed PR contains this role return"])
        self.assertTrue(needs)
        self.assertEqual(entry["needs_review"], "no cited landed PR contains this role return")

    def test_only_the_pairs_the_check_accepts_are_kept(self):
        # Synthetic epic 58: a landing PR also changed the acceptance and audit returns of other issues.
        tg.gh = (lambda old: lambda path, *a, **k: [{"filename": ".migration/returns/A.yaml"},
                                                    {"filename": ".migration/returns/B.yaml"}]
                 if "/files" in path else old(path))(tg.gh)
        entry, needs = re_.disposition("o/t", 1, {"state": "closed", "state_reason": "completed"},
                                       prove=lambda repo, n, e, **k: [] if e["returns"] == [".migration/returns/B.yaml"]
                                       else ["not this issue's"])
        self.assertFalse(needs)
        self.assertEqual(entry["returns"], [".migration/returns/B.yaml"])
        self.assertEqual(entry["pull_requests"], [11])

    def test_open_and_superseded_issues_are_never_guessed(self):
        tg_prove = re_.tg.completed_evidence_problems
        re_.tg.completed_evidence_problems = lambda *a, **k: []
        try:
            report, review = re_.build("o/t", 9)
        finally:
            re_.tg.completed_evidence_problems = tg_prove
        by = {e["number"]: e for e in report["issues"]}
        self.assertEqual(report["scope"], "slice-epic-descendants")
        self.assertEqual(by[2]["disposition"], "retained-open")
        self.assertEqual(by[2]["outstanding"], "")
        self.assertEqual(by[3]["disposition"], "superseded")
        self.assertIsNone(by[3]["replacement"])
        self.assertEqual(review, 2)


if __name__ == "__main__":
    unittest.main()


class PartnerTest(unittest.TestCase):
    """M7, the .NET stand-in: BCR-101's spec was proven only with BCR-102's Migrator return (a sequential spec),
    and the writer, trying one PR and one return at a time, left it `needs_review`."""

    def test_an_unproven_spec_is_paired_with_a_proven_migrator_entry(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import reconcile_epic as re_
        spec = (37, ".migration/returns/BCR-101.afs-characterizer.yaml")
        mig = {"number": 35, "disposition": "completed", "pull_requests": [44],
               "returns": [".migration/returns/BCR-102.afs-migrator.yaml"]}

        def prove(repo, number, item, notice=None):
            return [] if set(item["returns"]) == {spec[1], mig["returns"][0]} and set(item["pull_requests"]) == {37, 44} \
                else ["a stacked spec counts only with a passing Migrator return"]
        entry = re_.with_partner("o/r", 34, {}, [mig], prove=prove, own=[spec])
        self.assertEqual(entry, {"number": 34, "disposition": "completed", "pull_requests": [37, 44],
                                 "returns": [spec[1], mig["returns"][0]]})
        self.assertIsNone(re_.with_partner("o/r", 34, {}, [], prove=prove, own=[spec]))
        self.assertIsNone(re_.with_partner("o/r", 35, {}, [mig], prove=prove, own=[(44, mig["returns"][0])]))


class LineageTest(unittest.TestCase):
    def test_a_continued_ticket_takes_the_evidence_of_its_chain_only(self):
        """M7: #132 → #156 → #161; #161's entry is proven, #132's wasn't."""
        parents = {132: None, 156: 132, 161: 156, 200: None}
        leaf = {"number": 161, "disposition": "completed", "pull_requests": [162],
                "returns": [".migration/returns/BWC-104.afs-migrator.yaml"]}
        stranger = {"number": 200, "disposition": "completed", "pull_requests": [201], "returns": ["x"]}
        tried = []

        def prove(repo, number, entry, notice=None):
            tried.append(entry["pull_requests"][0])
            return [] if entry["pull_requests"] == [162] else ["no"]

        def ancestors(repo, n):
            out, p = [], parents.get(n)
            while p:
                out.append(p)
                p = parents.get(p)
            return out
        with mock.patch.object(re_.tg, "_ancestors", side_effect=ancestors):
            entry = re_.with_lineage("o/r", 132, [stranger, leaf], prove=prove)
        self.assertEqual(entry["pull_requests"], [162])
        self.assertEqual(entry["number"], 132)
        self.assertNotIn(201, tried, "an issue outside the chain isn't tried")


class OwnerPrTest(unittest.TestCase):
    def test_a_return_naming_another_merged_pr_is_cited_with_it(self):
        """M7 #185: its return named #182, the PR below it, and landed through #186; the pair (#186, return)
        failed with "owning PR #182 is missing", and the entry was left for review."""
        ret = ".migration/returns/issue-185.afs-characterizer.yaml"

        def prove(repo, number, entry, notice=None):
            return [] if set(entry["pull_requests"]) == {182, 186} else ["owning PR #182 is missing"]
        with mock.patch.object(re_, "landing_prs", return_value=[186]), \
                mock.patch.object(re_, "changed_returns", return_value=[ret]), \
                mock.patch.object(re_, "owning_pr", return_value=182):
            entry, needs = re_.disposition("o/r", 185, {"state": "closed", "state_reason": "completed"}, prove=prove)
        self.assertFalse(needs, entry)
        self.assertEqual(entry["pull_requests"], [182, 186])
        self.assertEqual(entry["returns"], [ret])


class CloudForbiddenTest(unittest.TestCase):
    def test_a_403_says_whose_step_this_is(self):
        """M7 stand-in #312: the slice Auditor's cloud token couldn't read the epic's sub-issues."""
        import contextlib, io
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(re_.tg, "has_complete_history", return_value=True), \
                mock.patch.object(re_, "link_unlinked", side_effect=SystemExit("gh api repos/o/r/issues/211/sub_issues: gh: HTTP 403")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(re_.main(["--repo", "o/r", "--epic", "211", "--dry-run"]), 2)
        self.assertIn("the Program Orchestrator's step (afs-slice-acceptance §2)", out.getvalue())
