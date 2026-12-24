"""A work issue that names the slice epic but isn't under it fails reconciliation, and reconcile_epic links it
(M7: the Auditor's fix ticket #57 on the stand-in was never linked under epic #33)."""
import contextlib
import io
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import reconcile_epic  # noqa: E402
import ticket_guard  # noqa: E402


def ref(number, body, *, pr=False, repo="o/r", labels=()):
    issue = {"number": number, "id": 1000 + number, "body": body, "repository": {"full_name": repo},
             "labels": [{"name": n} for n in labels]}
    if pr:
        issue["pull_request"] = {}
    return {"event": "cross-referenced", "source": {"type": "issue", "issue": issue}}


TIMELINE = [
    ref(57, "Fix the gaps. Parent #33.\n\nAFS-SCOPE: tests/\n"),          # unlinked work: found
    ref(35, "AFS-SCOPE: src/\n"),                                          # already under the epic
    ref(50, "Ruling on errors for #33."),                                  # a ruling: no AFS-SCOPE
    ref(59, "Closes #57. AFS-SCOPE: x", pr=True),                          # a PR, not an issue
    ref(70, "AFS-SCOPE: y", repo="o/other"),                               # another repository
    ref(71, "AFS-SCOPE: y", labels=("wayfinder:research",)),               # research is out of scope
    {"event": "labeled"},
]


class UnlinkedWork(unittest.TestCase):
    def gh(self, endpoint, *args, data=None):
        self.calls.append((endpoint, args, data))
        if endpoint.startswith("repos/o/r/issues/33/timeline?"):
            return TIMELINE
        if endpoint.startswith("repos/o/r/issues/33/sub_issues?"):
            return [{"number": 34, "labels": []}, {"number": 35, "labels": []}]
        if endpoint.endswith("/sub_issues?per_page=100&page=1"):
            return []
        return {}

    def setUp(self):
        self.calls = []

    def test_only_same_repo_work_issues_outside_the_epic_are_found(self):
        self.assertEqual(sorted(ticket_guard.unlinked_work("o/r", 33, {34, 35}, self.gh)), [57])

    def test_reconcile_epic_links_them_under_the_epic(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(reconcile_epic.link_unlinked("o/r", 33, self.gh), [57])
        self.assertIn(("repos/o/r/issues/33/sub_issues", ("-X", "POST"), {"sub_issue_id": 1057}), self.calls)
        self.assertIn("linked #57 under epic #33", out.getvalue())

    def test_a_dry_run_links_nothing(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(reconcile_epic.link_unlinked("o/r", 33, self.gh, dry_run=True), [57])
        self.assertFalse([c for c in self.calls if c[1]])
        self.assertIn("would link #57", out.getvalue())


if __name__ == "__main__":
    unittest.main()
