"""tools/ticket_guard.py (ADR-0029): a ticket closed before its work reached the default branch is reopened."""
import pathlib
import sys
import unittest
import base64
import contextlib
import io
import os
import subprocess
import tempfile
from unittest import mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import ticket_guard  # noqa: E402
import check_slice_returns  # noqa: E402
import fog_rewalk  # noqa: E402
import validate  # noqa: E402


class TicketGuardTest(unittest.TestCase):
    def run_guard(self, issue, pulls):
        calls = []

        def gh(path, *args, data=None):
            calls.append((path, args, data))
            if path == "repos/o/r/issues/129":
                return issue if not args else {}
            if path == "repos/o/r":
                return {"default_branch": "main"}
            if path.startswith("repos/o/r/pulls?"):
                return pulls
            return {}
        orig, ticket_guard.gh = ticket_guard.gh, gh
        try:
            self.assertEqual(ticket_guard.main(["--repo", "o/r", "--issue", "129"]), 0)
        finally:
            ticket_guard.gh = orig
        return [c for c in calls if c[1][:2] == ("-X", "PATCH")]

    CLOSED = {"state": "closed", "state_reason": "completed"}

    def test_reopens_when_an_open_pr_into_main_still_fixes_it(self):
        reopened = self.run_guard(self.CLOSED, [{"number": 141, "state": "open", "body": "Work.\n\n- Fixes #129"}])
        self.assertEqual(reopened, [("repos/o/r/issues/129", ("-X", "PATCH"), {"state": "open"})])

    def test_leaves_it_closed_otherwise(self):
        self.assertEqual(self.run_guard(self.CLOSED, [{"number": 7, "state": "open", "body": "Fixes #1290"}]), [],
                         "another issue number")
        self.assertEqual(self.run_guard(self.CLOSED, [{"number": 7, "state": "open", "body": "Mentions #129"}]), [],
                         "a mention is not a fix")
        self.assertEqual(self.run_guard({"state": "closed", "state_reason": "not_planned"},
                                        [{"number": 141, "state": "open", "body": "Fixes #129"}]), [],
                         "closed as not planned")
        self.assertEqual(self.run_guard(self.CLOSED, []), [], "its work PR already merged")

    def test_closing_keywords(self):
        for body in ("fixes #129", "Closes: #129", "resolved o/r#129", "FIX #129"):
            self.assertTrue(ticket_guard.open_fixers([{"state": "open", "body": body}], 129), body)


class TicketReconciliationTest(unittest.TestCase):
    RETURN = """role: afs-verifier
ticket: T1
issue: o/r#1
pr: o/r#101
verdict: pass
gates: null
evidence_logs: []
findings: []
tests_added: []
ledger_issues: []
quirk_tickets: []
"""
    FAILED_RETURN = RETURN.replace("ticket: T1", "ticket: T3").replace("issue: o/r#1", "issue: o/r#3") \
        .replace("pr: o/r#101", "pr: o/r#103").replace("verdict: pass", "verdict: changes-required")
    REPORT = ".migration/evidence/ticket-reconciliation/99.yaml"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)
        self.git("init", "-q", "--initial-branch=fixture-base")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.invalid")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def write_report(self, issues):
        path = self.root / self.REPORT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump({"epic": 99, "scope": "slice-epic-descendants", "issues": issues}),
                        encoding="utf-8")

    def setup_completed_stack(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "work-pr")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        (returns / "T1.afs-verifier.yaml").write_text(self.RETURN, encoding="utf-8")
        (returns / "T2.afs-verifier.yaml").write_text(
            self.RETURN.replace("ticket: T1", "ticket: T2").replace("issue: o/r#1", "issue: o/r#2")
            .replace("pr: o/r#101", "pr: o/r#102"), encoding="utf-8")
        (self.root / "work.txt").write_text("accepted work\n", encoding="utf-8")
        head = self.commit("accepted work head")
        self.git("checkout", "-qb", "accepted-main", base)
        (self.root / "carrier.txt").write_text("carried by another PR\n", encoding="utf-8")
        self.git("add", "carrier.txt")
        self.git("commit", "-qm", "carrier changes")
        self.git("merge", "--no-ff", "work-pr", "-m", "carrier PR integration")
        main = self.git("rev-parse", "HEAD")
        self.write_report([
            {"number": 1, "disposition": "completed", "pull_requests": [101],
             "returns": [".migration/returns/T1.afs-verifier.yaml"]},
            {"number": 2, "disposition": "completed", "pull_requests": [101, 102],
             "returns": [".migration/returns/T2.afs-verifier.yaml"]},
        ])
        self.commit("reconciliation evidence")
        return head, main

    def children(self, issues):
        return {f"repos/o/r/issues/{number}/sub_issues?per_page=100&page=1": []
                for number in [99, *(i["number"] for i in issues)]}

    def run_reconciliation(self, issues, pulls, contents=None, *, report_exists=True, labels=None,
                           report_issues=None, issue_details=None, extra=("--reopen",), timeline=None):
        if report_exists:
            self.write_report(report_issues if report_issues is not None else issues)
            self.commit("reconciliation evidence")
        calls = []
        children = self.children(issues)

        def gh(endpoint, *args, data=None):
            calls.append((endpoint, args, data))
            if endpoint == "repos/o/r/issues/99":
                return {"number": 99, "state": "closed", "labels": [{"name": "afs:slice"}]}
            if endpoint.endswith("/comments") or args:
                return {}
            if endpoint.startswith("repos/o/r/issues/99/timeline?"):
                return timeline or []
            if endpoint in children:
                if endpoint.endswith("/99/sub_issues?per_page=100&page=1"):
                    return labels if labels is not None else [
                        {"number": i["number"], "title": f"T{i['number']}", "state": "closed",
                         "state_reason": "completed", "labels": []} for i in issues
                    ]
                return []
            if endpoint.startswith("repos/o/r/issues/") and "/sub_issues?" not in endpoint:
                number = int(endpoint.rsplit("/", 1)[1])
                if issue_details and number in issue_details:
                    return issue_details[number]
                if number == 4:
                    return {"number": number, "state": "closed", "state_reason": "completed", "title": f"T{number}"}
                return {"number": number, "state": "open", "title": f"T{number}"}
            if endpoint.startswith("repos/o/r/pulls/"):
                pull_number = int(endpoint.split("/")[4].split("?", 1)[0])
                if "/files?" in endpoint:
                    return pulls[pull_number].get("files", [])
                return pulls[pull_number]
            if endpoint.startswith("repos/o/r/contents/"):
                return contents[endpoint]
            return {}

        output = io.StringIO()
        with mock.patch.object(ticket_guard, "gh", side_effect=gh), \
                contextlib.redirect_stdout(output):
            ticket_guard.PENDING.update(pull=None, closes=frozenset())
            try:
                result = ticket_guard.main(["--repo", "o/r", "--reconcile-epic", "99", *extra])
            finally:
                ticket_guard.PENDING.update(pull=None, closes=frozenset())
        return result, output.getvalue(), calls

    def pull(self, number, *, head, merged=False, body=""):
        return {"number": number, "state": "closed", "merged_at": "2026-11-05T00:00:00Z" if merged else None,
                "merge_commit_sha": head if merged else None, "head": {"sha": head}, "body": body}

    def historical_null_pr_return(self, *, changed=False, rule=True, superseded=False, timeline=None):
        path = self.root / ".migration/returns/T1.afs-verifier.yaml"
        path.parent.mkdir(parents=True)
        doc = yaml.safe_load(self.RETURN)
        doc["pr"] = None
        doc["gates"] = {"build": 0, "behavior": 0, "idiom": 0, "crap": 15,
                        "mutation_changed": 0.855, "regression": 0}
        path.write_text(yaml.safe_dump(doc), encoding="utf-8")
        installed_tools = self.root / ".migration/harness/tools"
        installed_tools.mkdir(parents=True)
        validator = installed_tools / "validate.py"
        validator.write_text("# Historical installed validator.\n", encoding="utf-8")
        owner = self.commit("historical completed return")
        if superseded:
            doc["issue"] = "o/r#2"
            path.write_text(yaml.safe_dump(doc), encoding="utf-8")
            owner = self.commit("historical sibling re-verification")
        if rule:
            validator.write_text('PR_ATTRIBUTION_RULE_V1 = "PR_ATTRIBUTION_RULE_V1"\n', encoding="utf-8")
            self.commit("introduce existing PR attribution rule")
        if changed:
            path.write_text(path.read_text(encoding="utf-8") + "# Later edit.\n", encoding="utf-8")
            self.commit("edit return after rule")
        issue = {"number": 1, "disposition": "completed", "pull_requests": [101],
                 "returns": [path.relative_to(self.root).as_posix()]}
        with mock.patch.object(validate, "HERE", installed_tools):
            self.assertEqual(validate.pre_rule_null_pr(path, self.root / ".migration"), rule and not changed)
            return self.run_reconciliation(
                [issue], {101: self.pull(101, head=owner, merged=True)},
                issue_details={
                    1: {"number": 1, "parent_issue_url": "https://api.github.com/repos/o/r/issues/99"},
                    2: {"number": 2, "parent_issue_url": "https://api.github.com/repos/o/r/issues/99"},
                },
                timeline=timeline,
            )

    def test_a_work_issue_naming_the_epic_but_not_under_it_fails(self):
        # M7: the Auditor's fix ticket (stand-in #57) said "parent #33" and was dispatched, but wasn't linked,
        # so the acceptance PR's reconciliation passed without it.
        stray = {"event": "cross-referenced", "source": {"issue": {
            "number": 57, "id": 1057, "body": "Parent #99.\n\nAFS-SCOPE: tests/\n", "labels": [],
            "repository": {"full_name": "o/r"}}}}
        result, output, _ = self.historical_null_pr_return(timeline=[stray])
        self.assertEqual(result, 1, output)
        self.assertIn("#57: a work issue (AFS-SCOPE) that names epic #99 but isn't under it", output)

    def test_superseded_unchanged_null_pr_return_retains_historical_exemption(self):
        result, output, _ = self.historical_null_pr_return(superseded=True)
        self.assertEqual(result, 0, output)
        self.assertIn("superseded attribution", output)
        self.assertIn("unchanged pre-rule null-PR return", output)

    def test_superseded_null_pr_return_edited_after_rule_requires_owning_pr(self):
        result, output, _ = self.historical_null_pr_return(superseded=True, changed=True)
        self.assertEqual(result, 1, output)
        self.assertIn("no owning PR reference", output)

    def test_completed_unchanged_null_pr_return_retains_existing_historical_exemption(self):
        result, output, _ = self.historical_null_pr_return()
        self.assertEqual(result, 0, output)
        self.assertIn("unchanged pre-rule null-PR return", output)

    def test_completed_null_pr_return_edited_after_rule_requires_owning_pr(self):
        result, output, _ = self.historical_null_pr_return(changed=True)
        self.assertEqual(result, 1, output)
        self.assertIn("no owning PR reference", output)

    def test_completed_null_pr_return_without_rule_history_requires_owning_pr(self):
        result, output, _ = self.historical_null_pr_return(rule=False)
        self.assertEqual(result, 1, output)
        self.assertIn("no owning PR reference", output)

    def test_completed_return_cannot_be_borrowed_from_another_issue(self):
        _, main = self.setup_completed_stack()
        issues = [
            {"number": 1, "disposition": "completed", "pull_requests": [101],
             "returns": [".migration/returns/T2.afs-verifier.yaml"]},
            {"number": 2, "disposition": "completed", "pull_requests": [101, 102],
             "returns": [".migration/returns/T2.afs-verifier.yaml"]},
        ]
        result, output, _ = self.run_reconciliation(issues, {
            101: self.pull(101, head=main, merged=True),
            102: self.pull(102, head=main),
        })
        self.assertEqual(result, 1, output)
        self.assertIn("does not attribute", output)

    def test_completed_return_requires_its_own_landed_pr_not_a_carrier_copy(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "work-pr-101")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        (returns / "T1.afs-verifier.yaml").write_text(self.RETURN, encoding="utf-8")
        (self.root / "work.txt").write_text("work from PR 101\n", encoding="utf-8")
        work_head = self.commit("work and verifier return")
        self.git("checkout", "-qb", "default-branch", base)
        (self.root / "docs.txt").write_text("unrelated docs\n", encoding="utf-8")
        self.git("add", "docs.txt")
        self.git("commit", "-qm", "unrelated PR 201")
        returns.mkdir(parents=True, exist_ok=True)
        (self.root / ".migration/returns/T1.afs-verifier.yaml").write_text(self.RETURN, encoding="utf-8")
        self.git("add", ".migration/returns/T1.afs-verifier.yaml")
        self.git("commit", "-qm", "copy return without PR 101 work")
        carrier = self.git("rev-parse", "HEAD")
        issue = {"number": 1, "disposition": "completed", "pull_requests": [201],
                 "returns": [".migration/returns/T1.afs-verifier.yaml"]}
        result, output, _ = self.run_reconciliation([issue], {
            101: self.pull(101, head=work_head),
            201: self.pull(201, head=carrier, merged=True),
        })
        self.assertEqual(result, 1, output)
        self.assertIn("owning PR #101", output)

    def test_carrier_copy_regression_is_independent_of_initial_branch_setting(self):
        for branch in ("main", "master", "default-branch"):
            with self.subTest(branch=branch), mock.patch.dict(os.environ, {
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "init.defaultBranch",
                    "GIT_CONFIG_VALUE_0": branch,
            }):
                result = unittest.TestResult()
                type(self)("test_completed_return_requires_its_own_landed_pr_not_a_carrier_copy").run(result)
                self.assertEqual(result.testsRun, 1)
                self.assertTrue(result.wasSuccessful(), result.errors + result.failures)

    def test_bootstrapper_blocked_validation_is_not_completed_evidence(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        blocked = """role: afs-bootstrapper
ticket: B1
issue: o/r#1
setup_pr: o/r#101
characterization_tier: B
tier_evidence: Isolated regression fixture.
capabilities: {met: 0, gap: 1, waived: 0, not_applicable: 0}
gap_tickets: []
validation: "blocked: normal installation was not attempted"
"""
        self.assertIsNotNone(ticket_guard._valid_return(blocked, ".migration/returns/B1.afs-bootstrapper.yaml"))
        (returns / "B1.afs-bootstrapper.yaml").write_text(blocked, encoding="utf-8")
        main = self.commit("blocked bootstrapper return")
        issue = {"number": 1, "disposition": "completed", "pull_requests": [101],
                 "returns": [".migration/returns/B1.afs-bootstrapper.yaml"]}
        result, output, _ = self.run_reconciliation([issue], {
            101: self.pull(101, head=main, merged=True),
        })
        self.assertEqual(result, 1, output)
        self.assertIn("Bootstrapper validation is not an explicit pass", output)

    def test_bootstrapper_pass_with_limitations_remains_a_passing_outcome(self):
        returned = """role: afs-bootstrapper
ticket: B1
issue: o/r#1
setup_pr: o/r#101
characterization_tier: B
tier_evidence: Isolated regression fixture.
capabilities: {met: 1, gap: 0, waived: 0, not_applicable: 0}
gap_tickets: []
validation: "pass with limitations: optional service is unavailable"
"""
        doc = ticket_guard._valid_return(returned, ".migration/returns/B1.afs-bootstrapper.yaml")
        self.assertIsNotNone(doc)
        self.assertIsNone(ticket_guard._role_outcome_problem(doc))

    def test_migrator_outcomes_use_its_gate_results_instead_of_verifier_fields(self):
        gates = {"build": 0, "behavior": 0, "idiom": 0, "crap": 4,
                 "mutation_changed": 0.9, "regression": 0}
        passing = {"role": "afs-migrator", "gates": gates, "handoff": None}
        failing = {"role": "afs-migrator", "gates": {**gates, "behavior": 1}, "handoff": None}
        self.assertIsNone(ticket_guard._role_outcome_problem(passing))
        self.assertIsNone(ticket_guard._role_outcome_problem(failing, failed=True))
        self.assertIn("no passing result", ticket_guard._role_outcome_problem(failing))

    def test_migrator_none_handoff_and_reasoned_na_follow_the_return_contract(self):
        gates = {"build": 0, "behavior": 0, "idiom": 0, "crap": 4,
                 "mutation_changed": "n/a: no mutable code changed", "regression": 0}
        passing = {"role": "afs-specialist-migrator", "gates": gates, "handoff": "none"}
        self.assertIsNone(ticket_guard._role_outcome_problem(passing))
        self.assertIsNotNone(ticket_guard._role_outcome_problem(passing, failed=True))
        returned = """role: afs-migrator
ticket: HR-04A
issue: o/r#1
pr: o/r#101
gates:
  build: 0
  behavior: 0
  idiom: 0
  crap: 4
  mutation_changed: "n/a: no mutable code changed"
  regression: 0
evidence_logs: []
ledger_updated: []
quirk_tickets: []
new_tickets: []
handoff: none
"""
        schema_valid = ticket_guard._valid_return(
            returned, ".migration/returns/HR-04A.afs-migrator.yaml")
        self.assertIsNotNone(schema_valid)
        self.assertIsNone(ticket_guard._role_outcome_problem(schema_valid))
        for invalid in (
                {**gates, "mutation_changed": "n/a: "},
                {**gates, "mutation_changed": None},
                {**gates, "mutation_changed": 1.1},
                {**gates, "mutation_changed": float("nan")},
                {**gates, "crap": -1},
                {**gates, "crap": float("inf")},
                {**gates, "crap": float("nan")},
                {**gates, "regression": None},
                {**gates, "build": 1},
        ):
            with self.subTest(gates=invalid):
                self.assertIsNotNone(ticket_guard._role_outcome_problem(
                    {"role": "afs-migrator", "gates": invalid, "handoff": "none"}))
        for handoff in ("", None, "none", "   "):
            with self.subTest(handoff=handoff):
                self.assertIsNotNone(ticket_guard._role_outcome_problem(
                    {"role": "afs-migrator", "gates": gates, "handoff": handoff}, failed=True))
        blocked = {"role": "afs-migrator", "gates": gates, "handoff": "blocked: external dependency"}
        self.assertIn("outstanding handoff", ticket_guard._role_outcome_problem(blocked))
        self.assertIsNone(ticket_guard._role_outcome_problem(blocked, failed=True))

    def test_completed_parent_ticket_return_is_attributed_to_its_actual_child_pr(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = ".migration/returns/T1.afs-verifier.yaml"
        passed = self.RETURN.replace("verdict: pass", "verdict: pass").replace("pr: o/r#101", "pr: o/r#102")
        (self.root / path).write_text(passed, encoding="utf-8")
        landed = self.commit("child work and parent-owned return")
        issue = {"number": 2, "disposition": "completed", "pull_requests": [102], "returns": [path]}
        child_pull = self.pull(102, head=landed, merged=True, body="Fixes #2")
        child_pull["files"] = [{"filename": path, "status": "modified"}]
        result, output, _ = self.run_reconciliation(
            [issue], {102: child_pull},
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={2: {"number": 2, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"}},
        )
        self.assertEqual(result, 0, output)

    PLANNER_RETURN = """role: afs-planner
ticket: T1
issue: o/r#1
plan: .migration/plan.md
slices: []
design_tickets: []
data_slices: []
unmapped_capabilities: []
open_questions: []
"""

    def continuation_fixture(self, *, closes=True, changes=True, snapshot_issue="o/r#1"):
        # Planner/Auditor/Coordinator returns carry no `pr:`; a later sibling (#5) rewrote the same file.
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        path = ".migration/returns/T1.afs-planner.yaml"
        (self.root / path).parent.mkdir(parents=True)
        (self.root / path).write_text(self.PLANNER_RETURN.replace("issue: o/r#1", f"issue: {snapshot_issue}"),
                                      encoding="utf-8")
        landed = self.commit("continuation lands the parent's return")
        (self.root / path).write_text(self.PLANNER_RETURN.replace("issue: o/r#1", "issue: o/r#5"),
                                      encoding="utf-8")
        self.commit("a later sibling rewrites the same return")
        issue = {"number": 2, "disposition": "completed", "pull_requests": [102], "returns": [path]}
        pull = self.pull(102, head=landed, merged=True, body="Fixes #2" if closes else "Updates #2")
        pull["files"] = [{"filename": path, "status": "modified"}] if changes else []
        parent = {"parent_issue_url": "https://api.github.com/repos/o/r/issues/1"}
        return self.run_reconciliation(
            [issue], {102: pull},
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={2: {"number": 2, **parent}, 5: {"number": 5, "state": "closed", **parent}},
        )

    def test_continuation_is_attributed_by_its_landed_snapshot_of_the_parent_return(self):
        result, output, _ = self.continuation_fixture()
        self.assertEqual(result, 0, output)

    def assert_continuation_rejected(self, **kwargs):
        result, output, _ = self.continuation_fixture(**kwargs)
        self.assertEqual(result, 1, output)
        self.assertIn("does not attribute to issue #2", output)

    def test_continuation_snapshot_needs_a_pr_that_closes_the_child(self):
        self.assert_continuation_rejected(closes=False)

    def test_continuation_snapshot_needs_a_pr_that_changed_the_return(self):
        self.assert_continuation_rejected(changes=False)

    def test_continuation_snapshot_must_name_the_parent_ticket(self):
        self.assert_continuation_rejected(snapshot_issue="o/r#3")

    def test_parent_ticket_return_cannot_borrow_a_parent_or_unrelated_pr(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = ".migration/returns/T1.afs-verifier.yaml"
        passed = self.RETURN.replace("pr: o/r#101", "pr: o/r#102")
        (self.root / path).write_text(passed, encoding="utf-8")
        landed = self.commit("unrelated carrier return")
        issue = {"number": 2, "disposition": "completed", "pull_requests": [102], "returns": [path]}
        result, output, _ = self.run_reconciliation(
            [issue], {102: self.pull(102, head=landed, merged=True, body="Updates #2")},
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={2: {"number": 2, "parent_issue_url":
                               "https://api.github.com/repos/o/r/issues/1"}},
        )
        self.assertEqual(result, 1, output)
        self.assertIn("child-work PR #102 does not close child issue #2", output)
        result, output, _ = self.run_reconciliation(
            [issue], {102: self.pull(102, head=landed, merged=True, body="Fixes #2")},
            report_exists=False,
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={2: {"number": 2, "parent_issue_url":
                               "https://api.github.com/repos/o/r/issues/3"}},
        )
        self.assertEqual(result, 1, output)
        self.assertIn("not the parent or a sibling of the child", output)

    def test_parent_ticket_returns_accept_separate_changed_child_work_and_current_owner_prs(self):
        cases = (
            (147, 129, 148, 154, "afs-migrator", 129, 0.795, "none", None),
            (149, 130, 150, 163, "afs-specialist-migrator", 130, 0.8, "none", 162),
            (155, 129, 156, 154, "afs-migrator", 129, 0.855, "none", None),
            (168, 131, 169, 177, "afs-verifier", 176, None, None, 176),
        )
        for child, parent, work_pr, owner_pr, role, artifact_issue, mutation, handoff, closes_current in cases:
            with self.subTest(child=child):
                (self.root / "base.txt").write_text(f"base {child}\n", encoding="utf-8")
                returns = self.root / ".migration/returns"
                returns.mkdir(parents=True, exist_ok=True)
                ticket = f"T{child}"
                path = f".migration/returns/{ticket}.{role}.yaml"
                if role.endswith("migrator"):
                    gates = {"build": 0, "behavior": 0, "idiom": 0, "crap": 4,
                             "mutation_changed": mutation, "regression": 0}
                    current_doc = {
                        "role": role, "ticket": ticket, "issue": f"o/r#{artifact_issue}",
                        "pr": f"o/r#{owner_pr}", "gates": gates, "evidence_logs": [],
                        "ledger_updated": [], "quirk_tickets": [], "new_tickets": [],
                        "handoff": handoff,
                    }
                    if role == "afs-specialist-migrator":
                        current_doc.update(specialty="data", specialty_evidence=[])
                    historical_doc = dict(current_doc)
                    if child == 147:
                        historical_doc["gates"] = {**gates, "mutation_changed": 0.795}
                else:
                    current_doc = yaml.safe_load(
                        self.RETURN.replace("ticket: T1", f"ticket: {ticket}")
                        .replace("issue: o/r#1", f"issue: o/r#{artifact_issue}")
                        .replace("pr: o/r#101", f"pr: o/r#{owner_pr}"))
                    historical_doc = dict(current_doc)
                if child == 147:
                    historical_doc["issue"] = f"o/r#{parent}"
                    historical_doc["pr"] = f"o/r#{work_pr}"
                    historical_doc["handoff"] = "blocked: prior mutation gate"
                returns_path = self.root / path
                returns_path.write_text(yaml.safe_dump(historical_doc), encoding="utf-8")
                work_head = self.commit(f"child {child} work return")
                current_text = yaml.safe_dump(current_doc)
                if yaml.safe_dump(historical_doc) == current_text:
                    current_head = work_head
                else:
                    returns_path.write_text(current_text, encoding="utf-8")
                    current_head = self.commit(f"current owner for child {child}")
                pulls = {
                    work_pr: self.pull(work_pr, head=work_head, body=f"Fixes #{child}"),
                    owner_pr: self.pull(
                        owner_pr, head=current_head, merged=True,
                        body=f"Fixes #{closes_current}" if closes_current else "Carries the current return"),
                }
                pulls[work_pr]["files"] = [{"filename": path, "status": "modified"}]
                issue_details = {
                    child: {"number": child,
                            "parent_issue_url": f"https://api.github.com/repos/o/r/issues/{parent}"},
                }
                if artifact_issue not in {child, parent}:
                    issue_details[artifact_issue] = {
                        "number": artifact_issue,
                        "parent_issue_url": f"https://api.github.com/repos/o/r/issues/{parent}",
                    }
                issue = {"number": child, "disposition": "completed",
                         "pull_requests": sorted({work_pr, owner_pr}), "returns": [path]}
                labels = [{"number": child, "title": f"child {child}", "state": "closed",
                           "state_reason": "completed", "labels": []}]
                result, output, _ = self.run_reconciliation(
                    [issue], pulls, labels=labels, issue_details=issue_details)
                self.assertEqual(result, 0, output)
                self.assertIn(f"verified by current PR #{owner_pr} and child PR #{work_pr}", output)

    def test_parent_ticket_child_work_pr_must_change_the_role_return_file(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = ".migration/returns/T1.afs-verifier.yaml"
        current = self.RETURN.replace("issue: o/r#1", "issue: o/r#3").replace(
            "pr: o/r#101", "pr: o/r#103")
        (returns / pathlib.Path(path).name).write_text(current, encoding="utf-8")
        current_head = self.commit("current sibling return")
        child_pr, owner_pr = 102, 103
        issue = {"number": 2, "disposition": "completed", "pull_requests": [child_pr, owner_pr],
                 "returns": [path]}
        result, output, _ = self.run_reconciliation(
            [issue], {
                child_pr: self.pull(child_pr, head=current_head, body="Fixes #2"),
                owner_pr: self.pull(owner_pr, head=current_head, merged=True, body="Fixes #3"),
            },
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={
                2: {"number": 2, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"},
                3: {"number": 3, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"},
            },
        )
        self.assertEqual(result, 1, output)
        self.assertIn("did not change the exact role return file", output)

    def test_parent_ticket_return_accepts_same_path_supersession_with_cited_child_pr(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = ".migration/returns/T1.afs-verifier.yaml"
        failed = self.RETURN.replace("pr: o/r#101", "pr: o/r#102").replace("verdict: pass",
                                                                           "verdict: changes-required")
        (self.root / path).write_text(failed, encoding="utf-8")
        failed_head = self.commit("failed child verifier return")
        passed = self.RETURN.replace("issue: o/r#1", "issue: o/r#3").replace("pr: o/r#101", "pr: o/r#103")
        (self.root / path).write_text(passed, encoding="utf-8")
        current_head = self.commit("current passing parent-owned return")
        issue = {"number": 2, "disposition": "completed", "pull_requests": [102, 103], "returns": [path]}
        child_pull = self.pull(102, head=failed_head, body="Fixes #2")
        child_pull["files"] = [{"filename": path, "status": "modified"}]
        result, output, _ = self.run_reconciliation(
            [issue], {
                102: child_pull,
                103: self.pull(103, head=current_head, merged=True, body="Fixes #3"),
            },
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={
                2: {"number": 2, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"},
                3: {"number": 3, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"},
            },
        )
        self.assertEqual(result, 0, output)

    def test_parent_ticket_history_does_not_replace_an_unlanded_current_owner(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = ".migration/returns/T1.afs-verifier.yaml"
        failed = self.RETURN.replace("pr: o/r#101", "pr: o/r#102")
        (self.root / path).write_text(failed, encoding="utf-8")
        failed_head = self.commit("landed child return")
        passed = self.RETURN.replace("pr: o/r#101", "pr: o/r#103")
        (self.root / path).write_text(passed, encoding="utf-8")
        self.commit("current pass from open owner")
        issue = {"number": 2, "disposition": "completed", "pull_requests": [102, 103], "returns": [path]}
        result, output, _ = self.run_reconciliation(
            [issue], {
                102: self.pull(102, head=failed_head, body="Fixes #2"),
                103: {"number": 103, "state": "open", "merged_at": None, "head": {"sha": "f" * 40},
                      "body": "Fixes #1"},
            },
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={2: {"number": 2, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"}},
        )
        self.assertEqual(result, 1, output)
        self.assertIn("PR #103 is still open", output)

    def test_ordinary_history_accepts_canonical_ticket_with_real_epic_parent(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = ".migration/returns/T1.afs-verifier.yaml"
        canonical = self.RETURN.replace("pr: o/r#101", "pr: o/r#102")
        (self.root / path).write_text(canonical, encoding="utf-8")
        canonical_head = self.commit("canonical ticket return")
        current_child = self.RETURN.replace("issue: o/r#1", "issue: o/r#3").replace(
            "pr: o/r#101", "pr: o/r#103")
        (self.root / path).write_text(current_child, encoding="utf-8")
        current_head = self.commit("sub-issue re-verification")
        issue = {"number": 1, "disposition": "completed", "pull_requests": [103], "returns": [path]}
        result, output, _ = self.run_reconciliation(
            [issue], {103: self.pull(103, head=current_head, merged=True, body="Fixes #3")},
            labels=[{"number": 1, "title": "canonical", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={
                1: {"number": 1, "parent_issue_url": "https://api.github.com/repos/o/r/issues/99"},
                3: {"number": 3, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"},
            },
        )
        self.assertEqual(result, 0, output)
        self.assertIn("Historical attribution is not a passing verdict", output)
        self.assertTrue(canonical_head)

    def test_generic_history_cannot_bypass_parent_child_pr_proof(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = ".migration/returns/T1.afs-verifier.yaml"
        child_return = self.RETURN.replace("issue: o/r#1", "issue: o/r#2").replace(
            "pr: o/r#101", "pr: o/r#102")
        (self.root / path).write_text(child_return, encoding="utf-8")
        self.commit("historical child return")
        passed = self.RETURN.replace("pr: o/r#101", "pr: o/r#103")
        (self.root / path).write_text(passed, encoding="utf-8")
        current_head = self.commit("parent return without child proof")
        issue = {"number": 2, "disposition": "completed", "pull_requests": [103], "returns": [path]}
        result, output, _ = self.run_reconciliation(
            [issue], {103: self.pull(103, head=current_head, merged=True, body="Fixes #1")},
            labels=[{"number": 2, "title": "child", "state": "closed", "state_reason": "completed",
                     "labels": []}],
            issue_details={2: {"number": 2, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"}},
        )
        self.assertEqual(result, 1, output)
        self.assertIn("parent-ticket continuation for issue #2 is not verified", output)

    def test_superseded_parent_owned_verifier_failure_and_completed_replacement(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "failed-child-verifier")
        failed_path = ".migration/returns/T1.afs-verifier.yaml"
        (self.root / failed_path).parent.mkdir(parents=True)
        failed = self.RETURN.replace("pr: o/r#101", "pr: o/r#103").replace("verdict: pass",
                                                                           "verdict: changes-required")
        (self.root / failed_path).write_text(failed, encoding="utf-8")
        failed_head = self.commit("failed child verifier")
        self.git("checkout", "-q", "--detach", base)
        replacement_path = ".migration/returns/T4.afs-verifier.yaml"
        (self.root / replacement_path).parent.mkdir(parents=True)
        passing = self.RETURN.replace("ticket: T1", "ticket: T4").replace("issue: o/r#1", "issue: o/r#4") \
            .replace("pr: o/r#101", "pr: o/r#104")
        (self.root / replacement_path).write_text(passing, encoding="utf-8")
        replacement_head = self.commit("replacement verifier passes")
        report = [
            {"number": 3, "disposition": "superseded", "replacement": 4,
             "failure": {"pull_request": 103, "return": failed_path}},
            {"number": 4, "disposition": "completed", "pull_requests": [104], "returns": [replacement_path]},
        ]
        result, output, _ = self.run_reconciliation(
            [{"number": 3, "disposition": "superseded"}, {"number": 4, "disposition": "completed"}], {
                103: self.pull(103, head=failed_head, body="Fixes #3"),
                104: self.pull(104, head=replacement_head, merged=True),
            }, contents={
                f"repos/o/r/contents/{failed_path}?ref={failed_head}": {
                    "encoding": "base64", "content": base64.b64encode(failed.encode()).decode()},
            },
            report_issues=report,
            labels=[
                {"number": 3, "title": "failed child", "state": "closed", "state_reason": "not_planned",
                 "labels": []},
                {"number": 4, "title": "replacement", "state": "closed", "state_reason": "completed",
                 "labels": []},
            ],
            issue_details={3: {"number": 3, "parent_issue_url": "https://api.github.com/repos/o/r/issues/1"}},
        )
        self.assertEqual(result, 0, output)

    def test_failed_parent_owned_return_requires_the_actual_child_and_closing_pr(self):
        path = ".migration/returns/T3.afs-verifier.yaml"
        failed = self.FAILED_RETURN.replace("issue: o/r#3", "issue: o/r#1")
        encoded = {"encoding": "base64", "content": base64.b64encode(failed.encode()).decode()}
        pull = {"number": 103, "state": "closed", "merged_at": None, "head": {"sha": "a" * 40},
                "body": "Fixes #3"}
        cases = (
            ("https://api.github.com/repos/o/r/issues/4", "Fixes #3", "not a child"),
            ("https://api.github.com/repos/o/r/issues/1", "Updates #3", "does not close child"),
        )
        for parent_url, body, problem in cases:
            with self.subTest(parent=parent_url, body=body):
                def gh(endpoint, *args, **kwargs):
                    if endpoint == f"repos/o/r/contents/{path}?ref={'a' * 40}":
                        return encoded
                    if endpoint == "repos/o/r/issues/3":
                        return {"number": 3, "parent_issue_url": parent_url}
                    return {}

                with mock.patch.object(ticket_guard, "gh", side_effect=gh):
                    with self.assertRaisesRegex(ValueError, problem):
                        ticket_guard._failed_role_return(
                            "o/r", 3, 103, path, {**pull, "body": body})

    def test_a_killed_session_is_evidenced_by_its_own_cancelled_run(self):
        # pilot DM-ACCEPT #387/#388: the cloud agent's one-hour limit killed it before it wrote a return
        pull = {"number": 388, "state": "closed", "merged_at": None, "head": {"ref": "copilot/dm-accept"}}
        run = {"name": "Running Copilot cloud agent", "head_branch": "copilot/dm-accept", "conclusion": "cancelled"}
        cases = (
            (run, [], None),
            ({**run, "conclusion": "success"}, [], "not cancelled"),
            ({**run, "head_branch": "other"}, [], "not the failure PR's branch"),
            ({**run, "name": "AFS harness check"}, [], "not an agent session run"),
            (run, [{"filename": ".migration/returns/X.afs-slice-coordinator.yaml"}], "has a return file"),
        )
        for value, files, problem in cases:
            with self.subTest(problem=problem):
                def gh(endpoint, *args, **kwargs):
                    if endpoint == "repos/o/r/actions/runs/42":
                        return value
                    if endpoint.startswith("repos/o/r/pulls/388/files"):
                        return files
                    return {}

                with mock.patch.object(ticket_guard, "gh", side_effect=gh):
                    if problem is None:
                        ticket_guard._killed_session("o/r", 42, pull)
                    else:
                        with self.assertRaisesRegex(ValueError, problem):
                            ticket_guard._killed_session("o/r", 42, pull)

    HANDOFF = "# T3\n\n## Handoff\n\n### Blockers\n\n- Copilot's firewall blocks the artifact host.\n"

    def handoff_fixture(self, *, handoff=".migration/handoffs/T3.md", text=HANDOFF, changed=True, merged=False):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "handed-off")
        (self.root / ".migration/handoffs").mkdir(parents=True)
        (self.root / ".migration/handoffs/T3.md").write_text(text, encoding="utf-8")
        failed_head = self.commit("session hands off")
        self.git("checkout", "-q", "--detach", base)
        replacement_path = ".migration/returns/T4.afs-verifier.yaml"
        (self.root / replacement_path).parent.mkdir(parents=True)
        (self.root / replacement_path).write_text(
            self.RETURN.replace("ticket: T1", "ticket: T4").replace("issue: o/r#1", "issue: o/r#4")
            .replace("pr: o/r#101", "pr: o/r#104"), encoding="utf-8")
        replacement_head = self.commit("replacement passes")
        failed_pull = self.pull(103, head=failed_head, body="Fixes #3", merged=merged)
        failed_pull["files"] = [{"filename": ".migration/handoffs/T3.md", "status": "added"}] if changed else []
        return self.run_reconciliation(
            [{"number": 3, "disposition": "superseded"}, {"number": 4, "disposition": "completed"}], {
                103: failed_pull, 104: self.pull(104, head=replacement_head, merged=True),
            }, contents={
                f"repos/o/r/contents/.migration/handoffs/T3.md?ref={failed_head}": {
                    "encoding": "base64", "content": base64.b64encode(text.encode()).decode()},
            },
            report_issues=[
                {"number": 3, "disposition": "superseded", "replacement": 4,
                 "failure": {"pull_request": 103, "handoff": handoff}},
                {"number": 4, "disposition": "completed", "pull_requests": [104], "returns": [replacement_path]},
            ],
            labels=[
                {"number": 3, "title": "handed off", "state": "closed", "state_reason": "not_planned",
                 "labels": []},
                {"number": 4, "title": "replacement", "state": "closed", "state_reason": "completed",
                 "labels": []},
            ],
        )

    def test_superseded_failure_can_be_evidenced_by_a_committed_handoff(self):
        result, output, _ = self.handoff_fixture()
        self.assertEqual(result, 0, output)

    def test_a_merged_handoff_pr_is_evidence_too(self):
        """M7 #101, #116: the session's blocker handoff PR merged as a record before the ticket was superseded."""
        result, output, _ = self.handoff_fixture(merged=True)
        self.assertEqual(result, 0, output)

    def withdrawn(self, *, state_reason="not_planned", ruling=None, comment=None):
        url = "https://github.com/o/r/issues/3#issuecomment-555"
        comment = comment or {"issue_url": "https://api.github.com/repos/o/r/issues/3", "user": {"type": "User"}}
        return self.run_reconciliation(
            [{"number": 3, "disposition": "withdrawn"}], {},
            report_issues=[{"number": 3, "disposition": "withdrawn", "ruling": url if ruling is None else ruling,
                            "note": f"{state_reason} {ruling} {comment}"}],    # a fresh commit per subtest
            labels=[{"number": 3, "title": "gap", "state": "closed", "state_reason": state_reason, "labels": []}],
            issue_details={555: comment})

    def test_a_ticket_a_person_ruled_out_is_withdrawn(self):
        """M7 #167: "not measured, not an acceptance gap": no replacement, no failed PR."""
        result, output, _ = self.withdrawn()
        self.assertEqual(result, 0, output)

    def test_withdrawn_needs_a_persons_ruling_on_that_issue(self):
        for kwargs, problem in (
                ({"ruling": ""}, "needs `ruling:`"),
                ({"ruling": "https://github.com/o/r/issues/4#issuecomment-555"}, "needs `ruling:`"),
                ({"comment": {"issue_url": "https://api.github.com/repos/o/r/issues/4", "user": {"type": "User"}}},
                 "not on issue #3"),
                ({"comment": {"issue_url": "https://api.github.com/repos/o/r/issues/3", "user": {"type": "Bot"}}},
                 "is not a person's"),
                ({"state_reason": "completed"}, "requires closure as not planned")):
            with self.subTest(problem=problem):
                result, output, _ = self.withdrawn(**kwargs)
                self.assertEqual(result, 1, output)
                self.assertIn(problem, output)

    def human_check(self, *, state_reason="completed", comparison=None, comment=None, assignee="approver"):
        url = "https://github.com/o/r/issues/3#issuecomment-777"
        profile = self.root / ".migration/profile.yaml"
        profile.parent.mkdir(parents=True, exist_ok=True)
        profile.write_text("signoff:\n  approvers: [approver]\n", encoding="utf-8")
        comment = comment or {"issue_url": "https://api.github.com/repos/o/r/issues/3", "user": {"type": "User"}}
        return self.run_reconciliation(
            [{"number": 3, "disposition": "human-check"}], {},
            report_issues=[{"number": 3, "disposition": "human-check",
                            "comparison": url if comparison is None else comparison,
                            "note": f"{state_reason} {comparison} {comment} {assignee}"}],
            labels=[{"number": 3, "title": "Human comparison", "state": "closed", "state_reason": state_reason,
                     "labels": [], "assignees": [{"login": assignee}]}],
            issue_details={777: comment})

    def test_a_human_check_closed_by_a_persons_comparison_is_recorded(self):
        """M7 #163: the deferred human check has no PR or return; a person's comparison closed it."""
        result, output, _ = self.human_check()
        self.assertEqual(result, 0, output)
        for kwargs, problem in (
                ({"comparison": ""}, "needs `comparison:`"),
                ({"comment": {"issue_url": "https://api.github.com/repos/o/r/issues/3", "user": {"type": "Bot"}}},
                 "is not a person's"),
                ({"state_reason": "not_planned"}, "requires closure as completed"),
                ({"assignee": "Copilot"}, "assigned to a sign-off approver")):
            with self.subTest(problem=problem):
                result, output, _ = self.human_check(**kwargs)
                self.assertEqual(result, 1, output)
                self.assertIn(problem, output)

    def test_handoff_failure_must_be_a_handoff_file_the_failed_pr_changed(self):
        result, output, _ = self.handoff_fixture(handoff=".migration/returns/T3.afs-verifier.yaml")
        self.assertEqual(result, 1, output)
        self.assertIn("failure.handoff must name", output)

    def test_handoff_failure_needs_the_failed_pr_to_change_it(self):
        result, output, _ = self.handoff_fixture(changed=False)
        self.assertEqual(result, 1, output)
        self.assertIn("doesn't change .migration/handoffs/T3.md", output)

    def test_handoff_failure_needs_recorded_blockers(self):
        result, output, _ = self.handoff_fixture(text="# T3\n\n## Handoff\n\nNothing blocked.\n")
        self.assertEqual(result, 1, output)
        self.assertIn("is not a handoff with blockers", output)

    def test_superseded_bootstrapper_failure_can_preserve_its_own_blocked_return(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "bootstrap-attempt")
        failed_path = ".migration/returns/B3.afs-bootstrapper.yaml"
        (self.root / failed_path).parent.mkdir(parents=True)
        failed = """role: afs-bootstrapper
ticket: B3
issue: o/r#3
setup_pr: o/r#103
characterization_tier: B
tier_evidence: Isolated regression fixture.
capabilities: {met: 0, gap: 1, waived: 0, not_applicable: 0}
gap_tickets: []
validation: "blocked: worker transport could not install dependencies"
"""
        self.assertIsNotNone(ticket_guard._valid_return(failed, failed_path))
        (self.root / failed_path).write_text(failed, encoding="utf-8")
        failed_head = self.commit("blocked bootstrapper attempt")
        self.git("checkout", "-q", "--detach", base)
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True, exist_ok=True)
        passing = """role: afs-verifier
ticket: T4
issue: o/r#4
pr: o/r#104
verdict: pass
gates: null
evidence_logs: []
findings: []
tests_added: []
ledger_issues: []
quirk_tickets: []
"""
        (returns / "T4.afs-verifier.yaml").write_text(passing, encoding="utf-8")
        replacement_head = self.commit("replacement passes")
        report = [
            {"number": 3, "disposition": "superseded", "replacement": 4,
             "failure": {"pull_request": 103, "return": failed_path}},
            {"number": 4, "disposition": "completed", "pull_requests": [104],
             "returns": [".migration/returns/T4.afs-verifier.yaml"]},
        ]
        issues = [{"number": 3, "disposition": "superseded"}, {"number": 4, "disposition": "completed"}]
        content_path = f"repos/o/r/contents/{failed_path}?ref={failed_head}"
        result, output, _ = self.run_reconciliation(issues, {
            103: self.pull(103, head=failed_head),
            104: self.pull(104, head=replacement_head, merged=True),
        }, contents={content_path: {"encoding": "base64",
                                    "content": base64.b64encode(failed.encode()).decode()}},
           report_issues=report, labels=[
               {"number": 3, "title": "failed bootstrap", "state": "closed", "state_reason": "not_planned",
                "labels": []},
               {"number": 4, "title": "replacement", "state": "closed", "state_reason": "completed",
                "labels": []},
           ])
        self.assertEqual(result, 0, output)

    def test_superseded_failure_return_cannot_be_borrowed_from_replacement_issue(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "failed-verification")
        borrowed_path = ".migration/returns/T4.afs-verifier.yaml"
        (self.root / borrowed_path).parent.mkdir(parents=True)
        borrowed = self.FAILED_RETURN.replace("ticket: T3", "ticket: T4").replace("issue: o/r#3", "issue: o/r#4")
        (self.root / borrowed_path).write_text(borrowed, encoding="utf-8")
        failed_head = self.commit("failed attempt with replacement return")
        self.git("checkout", "-q", "--detach", base)
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True, exist_ok=True)
        (returns / "T4.afs-verifier.yaml").write_text(
            self.RETURN.replace("ticket: T1", "ticket: T4").replace("issue: o/r#1", "issue: o/r#4")
            .replace("pr: o/r#101", "pr: o/r#104"), encoding="utf-8")
        replacement_head = self.commit("replacement passes")
        report = [
            {"number": 3, "disposition": "superseded", "replacement": 4,
             "failure": {"pull_request": 103, "return": borrowed_path}},
            {"number": 4, "disposition": "completed", "pull_requests": [104],
             "returns": [".migration/returns/T4.afs-verifier.yaml"]},
        ]
        content_path = f"repos/o/r/contents/{borrowed_path}?ref={failed_head}"
        result, output, _ = self.run_reconciliation(
            [{"number": 3, "disposition": "superseded"}, {"number": 4, "disposition": "completed"}], {
                103: self.pull(103, head=failed_head),
                104: self.pull(104, head=replacement_head, merged=True),
            }, contents={content_path: {"encoding": "base64",
                                        "content": base64.b64encode(borrowed.encode()).decode()}},
            report_issues=report,
            labels=[
                {"number": 3, "title": "failed verification", "state": "closed", "state_reason": "not_planned",
                 "labels": []},
                {"number": 4, "title": "replacement", "state": "closed", "state_reason": "completed",
                 "labels": []},
            ])
        self.assertEqual(result, 1, output)
        self.assertIn("does not belong to issue #3", output)

    def test_superseded_characterizer_failure_uses_exact_pr_head_without_pr_field(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "failed-characterization")
        failed_path = ".migration/returns/C3.afs-characterizer.yaml"
        (self.root / failed_path).parent.mkdir(parents=True)
        failed = """role: afs-characterizer
ticket: C3
issue: o/r#3
tier_used: {A: 0, B: 1, C: 0}
suite: {path: tests/fixture, cases: 2, passing: 1, run_log: .migration/evidence/runs/C3.md}
predicted_vs_observed: {match: 1, differs: 1}
ledger_updated: []
quirk_tickets: []
review_only_requests: []
"""
        self.assertIsNotNone(ticket_guard._valid_return(failed, failed_path))
        (self.root / failed_path).write_text(failed, encoding="utf-8")
        failed_head = self.commit("failed characterization")
        self.git("checkout", "-q", "--detach", base)
        replacement_path = ".migration/returns/T4.afs-verifier.yaml"
        (self.root / replacement_path).parent.mkdir(parents=True, exist_ok=True)
        passing = self.RETURN.replace("ticket: T1", "ticket: T4").replace("issue: o/r#1", "issue: o/r#4") \
            .replace("pr: o/r#101", "pr: o/r#104")
        (self.root / replacement_path).write_text(passing, encoding="utf-8")
        replacement_head = self.commit("replacement accepted")
        report = [
            {"number": 3, "disposition": "superseded", "replacement": 4,
             "failure": {"pull_request": 103, "return": failed_path}},
            {"number": 4, "disposition": "completed", "pull_requests": [104], "returns": [replacement_path]},
        ]
        content_path = f"repos/o/r/contents/{failed_path}?ref={failed_head}"
        result, output, _ = self.run_reconciliation(
            [{"number": 3, "disposition": "superseded"}, {"number": 4, "disposition": "completed"}], {
                103: self.pull(103, head=failed_head),
                104: self.pull(104, head=replacement_head, merged=True),
            }, contents={content_path: {"encoding": "base64",
                                        "content": base64.b64encode(failed.encode()).decode()}},
            report_issues=report,
            labels=[
                {"number": 3, "title": "failed characterization", "state": "closed",
                 "state_reason": "not_planned", "labels": []},
                {"number": 4, "title": "replacement", "state": "closed", "state_reason": "completed",
                 "labels": []},
            ])
        self.assertEqual(result, 0, output)

    def test_superseded_characterizer_return_from_another_issue_is_rejected(self):
        char_return = """role: afs-characterizer
ticket: C4
issue: o/r#4
tier_used: {A: 0, B: 1, C: 0}
suite: {path: tests/fixture, cases: 2, passing: 1, run_log: .migration/evidence/runs/C4.md}
predicted_vs_observed: {match: 1, differs: 1}
ledger_updated: []
quirk_tickets: []
review_only_requests: []
"""
        self.assertIsNotNone(ticket_guard._valid_return(char_return, ".migration/returns/C4.afs-characterizer.yaml"))
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / ".migration/returns/C4.afs-characterizer.yaml"
            path.parent.mkdir(parents=True)
            path.write_text(char_return)
            with mock.patch.object(ticket_guard, "gh", return_value={
                    "encoding": "base64", "content": base64.b64encode(char_return.encode()).decode()}):
                with self.assertRaisesRegex(ValueError, "does not belong to issue #3"):
                    ticket_guard._failed_role_return("o/r", 3, 103, path.relative_to(d).as_posix(),
                                                     {"head": {"sha": "a" * 40}})

    def test_real_gate_sequence_blocks_fog_for_open_nested_descendant(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        (returns / "T1.afs-verifier.yaml").write_text(self.RETURN, encoding="utf-8")
        main = self.commit("completed work and return")
        report = [
            {"number": 1, "disposition": "completed", "pull_requests": [101],
             "returns": [".migration/returns/T1.afs-verifier.yaml"]},
            {"number": 5, "disposition": "retained-open", "outstanding": "Finish the wrapper task.",
             "blocker": "Waiting on its owner."},
        ]
        self.write_report(report)
        self.commit("ticket dispositions")
        issues = {
            99: {"number": 99, "title": "slice", "html_url": "https://example.invalid/issues/99",
                "state": "closed", "labels": [{"name": "afs:slice"}]},
            1: {"number": 1, "title": "work", "state": "closed", "state_reason": "completed",
                "closed_at": "2026-11-05T12:00:00Z", "labels": []},
            5: {"number": 5, "title": "wrapper", "state": "open", "state_reason": None, "labels": []},
        }
        responses = {
            "repos/o/r/issues/99/sub_issues?per_page=100&page=1": [issues[1]],
            "repos/o/r/issues/1/sub_issues?per_page=100&page=1": [issues[5]],
            "repos/o/r/issues/5/sub_issues?per_page=100&page=1": [],
        }
        calls = []

        def gh(endpoint, *args, data=None):
            calls.append((endpoint, args, data))
            if endpoint == "repos/o/r/issues/99":
                return issues[99]
            if endpoint == "repos/o/r/issues/1":
                return issues[1]
            if endpoint == "repos/o/r/issues/5":
                return issues[5]
            if endpoint.startswith("repos/o/r/pulls/"):
                return self.pull(101, head=main, merged=True)
            if endpoint in responses:
                return responses[endpoint]
            if endpoint == "repos/o/r/issues?labels=wayfinder:map&state=open&per_page=10":
                return [{"number": 3, "title": "map", "body": "## Not yet specified\n- future question",
                         "html_url": "https://example.invalid/map"}]
            if endpoint == "repos/o/r/issues/3/sub_issues?per_page=100":
                return []
            if endpoint == "repos/o/r/issues":
                return {"id": 505, "html_url": "fixture-only-created"}
            return {}

        outputs = []
        output = io.StringIO()
        with mock.patch.object(ticket_guard, "gh", side_effect=gh), \
                mock.patch.object(check_slice_returns.fog_rewalk, "gh", side_effect=gh), \
                mock.patch.object(fog_rewalk, "gh", side_effect=gh), \
                mock.patch.object(check_slice_returns, "rule_since", return_value="2026-11-03T00:00:00Z"), \
                contextlib.redirect_stdout(output):
            reconciliation = ticket_guard.main(["--repo", "o/r", "--reconcile-epic", "99", "--reopen"])
            outputs.append(reconciliation)
            if reconciliation == 0:
                returns_result = check_slice_returns.main(["--repo", "o/r", "--epic", "99", "--reopen"])
                outputs.append(returns_result)
                if returns_result == 0:
                    outputs.append(fog_rewalk.main(["--repo", "o/r", "--epic", "99", "--closed-by", "alice"]))
        self.assertEqual(outputs, [0, 1])
        self.assertIn("#5 disposition=retained-open", output.getvalue())
        self.assertIn("#5 wrapper: still open", output.getvalue())
        self.assertFalse(any(c[0] == "repos/o/r/issues" for c in calls),
                         "the actual fog workflow function must not run after either failed gate")
        self.assertTrue(any(c[0] == "repos/o/r/issues/99" and c[1] == ("-X", "PATCH")
                            and c[2] == {"state": "open"} for c in calls),
                        "the existing return gate must reopen the epic")

    def test_same_path_historical_return_attributes_superseded_issue_but_current_pass_is_required(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = returns / "T1.afs-verifier.yaml"
        path.write_text(self.FAILED_RETURN.replace("ticket: T3", "ticket: T1")
                        .replace("issue: o/r#3", "issue: o/r#1")
                        .replace("pr: o/r#103", "pr: o/r#101"), encoding="utf-8")
        original_head = self.commit("original failed return")
        path.write_text(self.RETURN.replace("issue: o/r#1", "issue: o/r#2")
                        .replace("pr: o/r#101", "pr: o/r#102"), encoding="utf-8")
        current_head = self.commit("later passing re-verification return")
        report = [
            {"number": 1, "disposition": "completed", "pull_requests": [101, 102],
             "returns": [".migration/returns/T1.afs-verifier.yaml"]},
            {"number": 2, "disposition": "completed", "pull_requests": [102],
             "returns": [".migration/returns/T1.afs-verifier.yaml"]},
        ]
        result, output, _ = self.run_reconciliation(
            [{"number": 1, "disposition": "completed"}, {"number": 2, "disposition": "completed"}], {
                101: self.pull(101, head=original_head),
                102: self.pull(102, head=current_head, merged=True),
            }, report_issues=report,
            labels=[
                {"number": 1, "title": "original", "state": "closed", "state_reason": "completed", "labels": []},
                {"number": 2, "title": "re-verification", "state": "closed", "state_reason": "completed",
                 "labels": []},
            ])
        self.assertEqual(result, 0, output)
        self.assertIn("Historical attribution is not a passing verdict", output)

    def test_historical_failure_return_does_not_satisfy_completed_pass_evidence(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        path = returns / "T1.afs-verifier.yaml"
        failed = self.FAILED_RETURN.replace("ticket: T3", "ticket: T1").replace("issue: o/r#3", "issue: o/r#1") \
            .replace("pr: o/r#103", "pr: o/r#101")
        path.write_text(failed, encoding="utf-8")
        head = self.commit("failed verifier return")
        issue = {"number": 1, "disposition": "completed", "pull_requests": [101],
                 "returns": [".migration/returns/T1.afs-verifier.yaml"]}
        result, output, _ = self.run_reconciliation([issue], {
            101: self.pull(101, head=head, merged=True),
        })
        self.assertEqual(result, 1, output)
        self.assertIn("Verifier verdict is not pass", output)

    def test_completed_stacked_wrappers_accept_merged_and_exact_unmerged_integrated_heads(self):
        head, main = self.setup_completed_stack()
        issues = [
            {"number": 1, "disposition": "completed", "pull_requests": [101],
             "returns": [".migration/returns/T1.afs-verifier.yaml"]},
            {"number": 2, "disposition": "completed", "pull_requests": [101, 102],
             "returns": [".migration/returns/T2.afs-verifier.yaml"]},
        ]
        result, output, calls = self.run_reconciliation(issues, {
            101: self.pull(101, head=main, merged=True),
            102: self.pull(102, head=head),
        }, report_exists=False)
        self.assertEqual(result, 0, output)
        self.assertIn("gate=ticket-reconciliation epic=99 verdict=pass", output)
        self.assertFalse(any(c[1][:2] == ("-X", "PATCH") for c in calls), "check does not close work issues")

    def test_closed_unmerged_pr_without_its_exact_head_in_main_is_not_landing_evidence(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "unmerged-work")
        (self.root / "unmerged.txt").write_text("not on main\n", encoding="utf-8")
        unmerged_head = self.commit("unmerged work")
        self.git("checkout", "-q", "--detach", base)
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        (returns / "T1.afs-verifier.yaml").write_text(self.RETURN, encoding="utf-8")
        (self.root / "main.txt").write_text("default branch\n", encoding="utf-8")
        self.commit("default branch")
        issue = {"number": 1, "disposition": "completed", "pull_requests": [101],
                 "returns": [".migration/returns/T1.afs-verifier.yaml"]}
        result, output, _ = self.run_reconciliation([issue], {101: self.pull(101, head=unmerged_head)})
        self.assertEqual(result, 1, output)
        self.assertIn("no verified landing", output)

    def own_ticket_in_open_pr(self):
        """A coordinator's PR (#103, open) completes its own ticket #1 and commits the reconciliation file."""
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        returns = self.root / ".migration/returns"
        returns.mkdir(parents=True)
        (returns / "T1.afs-verifier.yaml").write_text(self.RETURN.replace("pr: o/r#101", "pr: o/r#103"),
                                                      encoding="utf-8")
        self.commit("coordinator work (the PR's merge commit in CI)")
        issues = [{"number": 1, "disposition": "completed", "pull_requests": [103],
                   "returns": [".migration/returns/T1.afs-verifier.yaml"]}]
        labels = [{"number": 1, "title": "T1", "state": "open", "labels": []}]
        pulls = {103: {"number": 103, "state": "open", "merged_at": None, "head": {"sha": "0" * 40},
                       "body": "Reconciles the slice.\n\nFixes #1"}}
        return issues, labels, pulls

    def test_as_if_merged_counts_the_prs_own_ticket_as_completed(self):
        # pilot #474: the coordinator's own ticket was open while it wrote the file, so it could only be checked
        # after merge, when the epic closed (15 problems, epic reopened). In the PR, check it as main will see it.
        issues, labels, pulls = self.own_ticket_in_open_pr()
        plain, out, _ = self.run_reconciliation(issues, pulls, labels=labels, extra=())
        self.assertEqual(plain, 1)
        self.assertIn("#1: completed disposition requires an issue closed as completed", out)
        result, out, calls = self.run_reconciliation(issues, pulls, labels=labels, report_exists=False,
                                                     extra=("--as-if-merged", "103"))
        self.assertEqual(result, 0, out)
        self.assertIn("as if PR #103 were merged: it closes [1]", out)
        self.assertFalse([c for c in calls if c[1]], "pre-merge mode never writes to GitHub")

    def test_as_if_merged_still_fails_a_wrong_disposition(self):
        issues, labels, pulls = self.own_ticket_in_open_pr()
        wrong = [dict(issues[0], disposition="retained-open")]
        result, out, _ = self.run_reconciliation(issues, pulls, labels=labels, report_issues=wrong,
                                                 extra=("--as-if-merged", "103"))
        self.assertEqual(result, 1)
        self.assertIn("#1: retained-open disposition requires an open issue", out)

    def test_as_if_merged_needs_an_open_pr(self):
        issues, labels, pulls = self.own_ticket_in_open_pr()
        pulls[103]["state"] = "closed"
        result, out, _ = self.run_reconciliation(issues, pulls, labels=labels, extra=("--as-if-merged", "103"))
        self.assertEqual(result, 2)
        self.assertIn("--as-if-merged needs an open PR", out)

    def test_skipped_reconciliation_reopens_epic_and_fails(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        result, output, calls = self.run_reconciliation([], {}, report_exists=False)
        self.assertEqual(result, 1, output)
        self.assertIn("missing", output)
        self.assertTrue(any(c[2] == {"state": "open"} for c in calls))
        self.assertTrue(any(c[0] == "repos/o/r/issues/99/comments" for c in calls))

    def test_superseded_failure_requires_replacement_and_preserved_failed_verifier_return(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        base = self.commit("base")
        self.git("checkout", "-qb", "failed-verification")
        failed_path = self.root / ".migration/returns/T3.afs-verifier.yaml"
        failed_path.parent.mkdir(parents=True)
        failed_path.write_text(self.FAILED_RETURN, encoding="utf-8")
        failed_head = self.commit("failed verifier return")
        self.git("checkout", "-q", "--detach", base)
        replacement_path = self.root / ".migration/returns/T4.afs-verifier.yaml"
        replacement_path.parent.mkdir(parents=True, exist_ok=True)
        replacement_path.write_text(
            self.RETURN.replace("ticket: T1", "ticket: T4").replace("issue: o/r#1", "issue: o/r#4")
            .replace("pr: o/r#101", "pr: o/r#104"), encoding="utf-8")
        (self.root / "main.txt").write_text("replacement landed\n", encoding="utf-8")
        main = self.commit("replacement accepted")
        report = [
            {"number": 3, "disposition": "superseded", "replacement": 4,
             "failure": {"pull_request": 103, "return": ".migration/returns/T3.afs-verifier.yaml"}},
            {"number": 4, "disposition": "completed", "pull_requests": [104],
             "returns": [".migration/returns/T4.afs-verifier.yaml"]},
        ]
        issues = [{"number": 3, "disposition": "superseded"}, {"number": 4, "disposition": "completed"}]
        content_path = ("repos/o/r/contents/.migration/returns/T3.afs-verifier.yaml"
                        f"?ref={failed_head}")
        encoded = base64.b64encode(self.FAILED_RETURN.encode()).decode()
        result, output, _ = self.run_reconciliation(issues, {
            103: self.pull(103, head=failed_head),
            104: self.pull(104, head=main, merged=True),
        }, contents={content_path: {"encoding": "base64", "content": encoded}}, report_issues=report,
           labels=[
               {"number": 3, "title": "failed verification", "state": "closed", "state_reason": "not_planned",
                "labels": []},
               {"number": 4, "title": "replacement verification", "state": "closed",
                "state_reason": "completed", "labels": []},
           ])
        self.assertEqual(result, 0, output)
        self.assertIn("superseded", output)
        self.assertNotEqual(failed_head, main)

    def test_explicit_retained_open_work_is_not_reported_as_stale(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        issue = {"number": 5, "disposition": "retained-open", "outstanding": "Finish the data import.",
                 "blocker": "Waiting for the operator-owned production snapshot."}
        result, output, _ = self.run_reconciliation([issue], {}, labels=[
            {"number": 5, "title": "data import", "state": "open", "state_reason": None, "labels": []}
        ])
        self.assertEqual(result, 0, output)
        self.assertIn("retained-open", output)

    def test_decision_map_research_and_issues_outside_the_epic_are_excluded(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        issue = {"number": 1, "disposition": "retained-open", "outstanding": "Work remains.",
                 "blocker": "Blocked by a concrete external dependency."}
        result, output, _ = self.run_reconciliation([issue], {}, labels=[
            {"number": 1, "title": "unfinished slice task", "state": "open", "labels": []},
            {"number": 2, "title": "decision research", "state": "open",
             "labels": [{"name": "wayfinder:research"}]},
        ])
        self.assertEqual(result, 0, output)
        self.assertIn("tickets=1", output)

    def test_unavailable_api_fails_explicitly(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        self.commit("base")
        with mock.patch.object(ticket_guard, "gh", side_effect=SystemExit("gh api unavailable")):
            with self.assertRaisesRegex(SystemExit, "unavailable"):
                ticket_guard.main(["--repo", "o/r", "--reconcile-epic", "99"])

    def test_shallow_history_fails_closed(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        head = self.commit("base")
        (self.root / ".git/shallow").write_text(head + "\n", encoding="utf-8")
        issue = {"number": 1, "disposition": "retained-open", "outstanding": "Work remains.",
                 "blocker": "Blocked by a concrete external dependency."}
        result, output, _ = self.run_reconciliation([issue], {}, labels=[
            {"number": 1, "title": "unfinished slice task", "state": "open", "labels": []}
        ])
        self.assertEqual(result, 1, output)
        self.assertIn("history unavailable", output)


if __name__ == "__main__":
    unittest.main()


class StackedLandingTest(unittest.TestCase):
    """Synthetic LC-ACCEPT: the Verifier PRs #79 and #85 merged into LL-02's branch (ADR-0040), which reached
    main as one squash commit (#75). Their own merge commits never entered main, so reconciliation said they
    had "no verified landing"."""
    MAIN = "c" * 40

    def landed(self, pulls, listing):
        def gh(endpoint, *args, **kwargs):
            if endpoint.startswith("repos/o/r/pulls?"):
                return listing.get(endpoint, [])
            return pulls[int(endpoint.rsplit("/", 1)[1])]
        with mock.patch.object(ticket_guard, "gh", side_effect=gh), \
                mock.patch.object(ticket_guard, "integrated", side_effect=lambda c: c == self.MAIN):
            ticket_guard.PENDING.update(pull=None, closes=frozenset())
            return ticket_guard._landed_pull("o/r", 85)

    def verifier(self, base="copilot/ll-02", merged="2026-11-09T19:50:00Z"):
        return {"number": 85, "state": "closed", "merged_at": merged, "merge_commit_sha": "v" * 40,
                "base": {"ref": base, "repo": {"default_branch": "main"}}}

    def migrator(self, merged="2026-11-09T19:55:00Z", sha=MAIN):
        return {"number": 75, "merged_at": merged, "merge_commit_sha": sha, "head": {"ref": "copilot/ll-02"}}

    LIST = "repos/o/r/pulls?state=closed&head=o:copilot/ll-02&per_page=20"

    def test_a_pr_merged_into_a_branch_that_landed_lands_with_it(self):
        self.assertEqual(self.landed({85: self.verifier()}, {self.LIST: [self.migrator()]}), self.MAIN)

    def test_the_branch_must_have_landed_after_the_pr_merged_into_it(self):
        with self.assertRaisesRegex(ValueError, "no verified landing"):
            self.landed({85: self.verifier()}, {self.LIST: [self.migrator(merged="2026-11-09T19:00:00Z")]})

    def test_a_branch_that_never_reached_main_lands_nothing(self):
        with self.assertRaisesRegex(ValueError, "no verified landing"):
            self.landed({85: self.verifier()}, {self.LIST: [self.migrator(sha="d" * 40)]})

    def test_a_pr_into_main_is_never_rescued(self):
        with self.assertRaisesRegex(ValueError, "no verified landing"):
            self.landed({85: self.verifier(base="main")}, {})


class MergedFailedAuditTest(unittest.TestCase):
    """A `gaps-remain` audit may land as evidence and still be superseded by a complete re-audit (synthetic #189)."""

    def run_check(self, role, verdict, merged=True, extra=None):
        import base64
        from unittest import mock
        text = (f"role: {role}\nticket: HM-AUDIT\nissue: o/r#189\nscope: hold-management\n"
                "report: .migration/evidence/hold-management/report.md\ncapabilities_checked: 6\n"
                "gaps:\n  - {class: untested, ledger_id: hold.place, ticket: null}\ngraph_inconsistencies: []\n"
                + (f"verdict: {verdict}\n" if verdict else "")
                + "acceptance_run: .migration/evidence/acceptance-runs/1-1.json\n" + (extra or ""))
        content = {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        pull = {"merged_at": "2026-11-24T00:00:00Z" if merged else None, "head": {"sha": "a" * 40}}
        failure = {"pull_request": 190, "return": ".migration/returns/HM-AUDIT.afs-auditor.yaml"}
        with mock.patch.object(ticket_guard, "_pull", return_value=pull), mock.patch.object(ticket_guard, "gh", return_value=content):
            return ticket_guard._merged_failed_audit("o/r", failure)

    def test_only_a_merged_gaps_remain_audit_qualifies(self):
        self.assertTrue(self.run_check("afs-auditor", "gaps-remain"))
        self.assertFalse(self.run_check("afs-auditor", "complete"))
        self.assertFalse(self.run_check("afs-auditor", "gaps-remain", merged=False))
        self.assertFalse(self.run_check("afs-verifier", "changes-required"))
        self.assertFalse(self.run_check("afs-migrator", None, extra="handoff: blocked\n"))


class ForeignCrossReferenceTest(unittest.TestCase):
    """Synthetic LI-ACCEPT2: a PR in martins-vds/ai-factory-eval cross-referenced #65; its number (235) was then
    looked up as a PR of the target, where #235 is an issue (404)."""

    def test_only_this_repositorys_pull_requests_count(self):
        def event(number, repo=None, url=None):
            issue = {"number": number, "pull_request": {"url": "u"}}
            if repo:
                issue["repository"] = {"full_name": repo}
            if url:
                issue["repository_url"] = url
            return {"event": "cross-referenced", "source": {"issue": issue}}

        timeline = [event(235, repo="martins-vds/ai-factory-eval"),
                    event(236, url="https://api.github.com/repos/martins-vds/ai-factory-eval"),
                    event(103, repo="Martins-VDS/Synthetic"),
                    event(104, url="https://api.github.com/repos/martins-vds/synthetic"),
                    event(105)]
        with mock.patch.object(ticket_guard, "gh", return_value=timeline):
            self.assertEqual(ticket_guard._issue_pull_references("martins-vds/synthetic", 65), [103, 104, 105])


class StackedCharacterizerTest(unittest.TestCase):
    """Synthetic LI-ACCEPT2: LI-01's spec landed with failing cases (LI-03, stacked on its branch, made the target
    pass) and LI-02 was a spec-only change; the guard could prove neither ticket complete."""

    LI01 = {"role": "afs-characterizer", "ticket": "LI-01", "pr": "#227", "handoff": ".migration/handoffs/LI-01.md",
            "suite": {"cases": 10, "passing": None}, "spec": {"cases": 11}}
    LI02 = {"role": "afs-characterizer", "ticket": "LI-02", "pr": "#231",
            "suite": {"cases": 0, "passing": "n/a: spec-only change; target replay suite not run"},
            "spec": {"cases": 11}}
    LI03 = {"role": "afs-migrator", "ticket": "LI-03", "pr": "#227",
            "gates": {"build": 0, "behavior": 0, "idiom": 0, "regression": 0, "crap": 7.0, "mutation_changed": 1.0}}

    def test_a_spec_only_change_passes(self):
        self.assertIsNone(ticket_guard._role_outcome_problem(self.LI02))
        with_handoff = dict(self.LI02, handoff=".migration/handoffs/LI-02.md")
        self.assertIsNotNone(ticket_guard._role_outcome_problem(with_handoff))
        no_spec = dict(self.LI02, spec={"cases": 0})
        self.assertIsNotNone(ticket_guard._role_outcome_problem(no_spec))

    def evidence(self, returns, li03_landed=True, li03_issue_state=("closed", "completed")):
        """Real attribution: a git repo whose HEAD holds both returns (LI-01 for #219, LI-03 for #230); GitHub
        and PR landing are faked. Synthetic LI-ACCEPT2's second run: the first fix mocked _return_at_head and so
        missed that LI-03's return never attributes to #219."""
        import os as _os
        import subprocess as _sp
        import tempfile as _tf
        import yaml as _yaml
        d = pathlib.Path(_tf.mkdtemp())
        g = lambda *a: _sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d, check=True,
                               capture_output=True, text=True).stdout.strip()
        g("init", "-q")
        (d / ".migration/returns").mkdir(parents=True)
        fixtures = ROOT / "tests/fixtures/returns"            # the real synthetic returns, repo renamed o/r
        text = lambda n: (fixtures / n).read_text().replace("martins-vds/ai-factory-synthetic-target", "o/r")
        (d / ".migration/returns/LI-01.afs-characterizer.yaml").write_text(text("LI-01.afs-characterizer.yaml"))
        li03 = text("LI-03.afs-migrator.yaml")
        if li03_landed:
            (d / ".migration/returns/LI-03.afs-migrator.yaml").write_text(li03)
        g("add", "-A")
        g("commit", "-qm", "LI-01 with LI-03 stacked (#227)")
        landing = g("rev-parse", "HEAD")
        if not li03_landed:
            (d / ".migration/returns/LI-03.afs-migrator.yaml").write_text(li03)
            g("add", "-A")
            g("commit", "-qm", "LI-03 elsewhere")
        state, reason = li03_issue_state

        def gh(path, *a, **k):
            n = int(path.rsplit("/", 1)[1]) if path.rsplit("/", 1)[1].isdigit() else None
            if "/issues/" in path and n:
                return {"number": n, "state": state if n == 230 else "closed",
                        "state_reason": reason if n == 230 else "completed"}
            return []
        cwd = _os.getcwd()
        _os.chdir(d)
        try:
            with mock.patch.object(ticket_guard, "gh", side_effect=gh), \
                    mock.patch.object(ticket_guard, "_landed_pull", side_effect=lambda repo, n: landing), \
                    mock.patch.object(ticket_guard, "_pull_closes_issue", return_value=True):
                return ticket_guard.completed_evidence_problems("o/r", 219, {"pull_requests": [227, 232],
                                                                             "returns": returns}, notice=lambda m: None)
        finally:
            _os.chdir(cwd)

    def test_a_stacked_spec_counts_with_the_migrator_return_that_landed_with_it(self):
        problems = self.evidence([".migration/returns/LI-01.afs-characterizer.yaml",
                                  ".migration/returns/LI-03.afs-migrator.yaml"])
        self.assertEqual(problems, [])

    def test_a_stacked_spec_alone_is_not_proof(self):
        problems = self.evidence([".migration/returns/LI-01.afs-characterizer.yaml"])
        self.assertEqual(len(problems), 1)
        self.assertIn("a stacked spec counts only with a passing Migrator return", problems[0])

    def test_the_migrator_return_must_land_in_the_same_commit(self):
        problems = self.evidence([".migration/returns/LI-01.afs-characterizer.yaml",
                                  ".migration/returns/LI-03.afs-migrator.yaml"], li03_landed=False)
        self.assertTrue(problems)

    def test_the_partners_own_ticket_must_be_completed(self):
        problems = self.evidence([".migration/returns/LI-01.afs-characterizer.yaml",
                                  ".migration/returns/LI-03.afs-migrator.yaml"], li03_issue_state=("open", None))
        self.assertTrue(any("does not attribute" in p or "stacked spec" in p for p in problems), problems)

    def test_a_partner_no_stacked_spec_uses_is_still_refused(self):
        problems = self.evidence([".migration/returns/LI-03.afs-migrator.yaml"])
        self.assertTrue(problems, "another ticket's return alone doesn't prove #219")


class SequentialSpecTest(unittest.TestCase):
    """M7, the .NET stand-in: BCR-101's spec landed first (`passing: n/a: target not built`), and BCR-102, blocked
    by it, passed it 7/7 in a later PR. Reconciliation knew only spec-only and same-commit stacked specs."""

    SPEC = ("role: afs-characterizer\nticket: BCR-101\nissue: o/r#34\npr: '#37'\nhandoff: null\n"
            "suite: {cases: 7, passing: 'n/a: target not built'}\nspec: {cases: 7}\n")
    MIG = ("role: afs-migrator\nticket: BCR-102\nissue: o/r#35\npr: '#44'\nhandoff: null\n"
           "gates: {build: 0, behavior: 0, idiom: 0, regression: 0, crap: 2.0, mutation_changed: 1.0, spec: %s}\n")

    def evidence(self, spec_gate="0", order=("spec", "mig")):
        import os as _os
        import subprocess as _sp
        import tempfile as _tf
        import yaml as _yaml
        d = pathlib.Path(_tf.mkdtemp())
        g = lambda *a: _sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d, check=True,
                               capture_output=True, text=True).stdout.strip()
        g("init", "-q")
        (d / ".migration/returns").mkdir(parents=True)
        files = {"spec": ("BCR-101.afs-characterizer.yaml", self.SPEC, 37),
                 "mig": ("BCR-102.afs-migrator.yaml", self.MIG % spec_gate, 44)}
        landed = {}
        for key in order:
            name, text, pr = files[key]
            (d / ".migration/returns" / name).write_text(text)
            g("add", "-A")
            g("commit", "-qm", f"{name} (#{pr})")
            landed[pr] = g("rev-parse", "HEAD")

        def gh(path, *a, **k):
            last = path.rsplit("/", 1)[1]
            return {"number": int(last), "state": "closed", "state_reason": "completed"} if last.isdigit() else []
        cwd = _os.getcwd()
        _os.chdir(d)
        try:
            with mock.patch.object(ticket_guard, "gh", side_effect=gh), \
                    mock.patch.object(ticket_guard, "_landed_pull", side_effect=lambda repo, n: landed[n]), \
                    mock.patch.object(ticket_guard, "_pull_closes_issue", return_value=True), \
                    mock.patch.object(ticket_guard, "_valid_return", side_effect=lambda text, path: _yaml.safe_load(text)):
                return ticket_guard.completed_evidence_problems(
                    "o/r", 34, {"pull_requests": [37, 44],
                                "returns": [".migration/returns/BCR-101.afs-characterizer.yaml",
                                            ".migration/returns/BCR-102.afs-migrator.yaml"]}, notice=lambda m: None)
        finally:
            _os.chdir(cwd)

    def test_a_spec_passed_later_by_the_migrator_it_blocks_is_complete(self):
        self.assertEqual(self.evidence(), [])

    def test_a_later_migrator_that_deferred_the_spec_to_ci_completes_it(self):
        # WSL on #504: BCD-101 → BCD-102, the first `gates.spec: ci` return, would have left BCD-101 incomplete
        self.assertEqual(self.evidence(spec_gate="ci"), [])

    def test_the_later_migrator_must_record_the_spec_passing(self):
        problems = self.evidence(spec_gate="'n/a: not run'")
        self.assertTrue(any("sequential spec" in p for p in problems), problems)

    def test_a_migrator_return_that_landed_before_the_spec_is_not_proof(self):
        self.assertTrue(self.evidence(order=("mig", "spec")))


class SignoffLandingTest(unittest.TestCase):
    """LI-SIGNOFF: recording human_check: passed in LI-ACCEPT2's return made #256's landing proof fail."""

    def test_a_later_human_check_edit_keeps_the_acceptance_landed(self):
        import subprocess as _sp
        import tempfile as _tf
        import os as _os
        import yaml as _yaml
        d = pathlib.Path(_tf.mkdtemp())
        g = lambda *a: _sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d, check=True,
                               capture_output=True, text=True).stdout.strip()
        g("init", "-q")
        path = ".migration/returns/LI-ACCEPT2.afs-program-orchestrator.yaml"
        doc = {"role": "afs-program-orchestrator", "ticket": "LI-ACCEPT2", "issue": "o/r#256", "pr": "o/r#271",
               "phase": 6, "decisions": [], "dispatched": [], "awaiting_human": [], "next_step": "x",
               "acceptance": {"slice": "library-info", "report": "r.md", "gates": "all-green",
                              "human_check": "requested", "quirk_tickets": []}}
        (d / ".migration/returns").mkdir(parents=True)
        (d / path).write_text(_yaml.safe_dump(doc))
        g("add", "-A")
        g("commit", "-qm", "acceptance #271")
        landed = g("rev-parse", "HEAD")
        signed = dict(doc, acceptance=dict(doc["acceptance"], human_check="passed", human_check_issues=[]))
        rewritten = dict(signed, acceptance=dict(signed["acceptance"], gates="rewritten"))
        cwd = _os.getcwd()
        _os.chdir(d)
        try:
            with mock.patch.object(ticket_guard, "_valid_return", side_effect=lambda text, p: _yaml.safe_load(text)):
                self.assertTrue(ticket_guard._return_in_commit(path, signed, landed))
                self.assertFalse(ticket_guard._return_in_commit(path, rewritten, landed), "only the human check")
                other = dict(signed, role="afs-auditor")
                self.assertFalse(ticket_guard._return_in_commit(path, other, landed))
        finally:
            _os.chdir(cwd)


class ContinuationLineageTest(unittest.TestCase):
    """M7, the .NET stand-in: tickets continued as sub-issues of sub-issues (#165 → #173, #132 → #156 → #161). The
    final return names the deepest issue, and reconciliation attributed only a parent or sibling."""

    RET = ("role: afs-migrator\nticket: '173'\nissue: o/r#173\npr: '#174'\nhandoff: none\n"
           "gates: {build: 0, behavior: 0, idiom: 0, regression: 0, crap: 1.0, mutation_changed: 'n/a: none'}\n")
    PARENTS = {165: 70, 173: 165, 180: 70, 132: 70, 156: 132, 161: 156, 95: 70, 120: 95, 123: 120}

    def evidence(self, issue=165, states=None, closes=(173,), ret=None):
        import os as _os
        import subprocess as _sp
        import tempfile as _tf
        import yaml as _yaml
        d = pathlib.Path(_tf.mkdtemp())
        g = lambda *a: _sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d, check=True,
                               capture_output=True, text=True).stdout.strip()
        g("init", "-q")
        (d / ".migration/returns").mkdir(parents=True)
        (d / ".migration/returns/173.afs-migrator.yaml").write_text(ret or self.RET)
        g("add", "-A")
        g("commit", "-qm", "173 (#174)")
        landing = g("rev-parse", "HEAD")
        states = states or {}

        def gh(path, *a, **k):
            last = path.rsplit("/", 1)[1]
            if "/issues/" in path and last.isdigit():
                n = int(last)
                parent = self.PARENTS.get(n)
                state, reason = states.get(n, ("closed", "completed"))
                return {"number": n, "state": state, "state_reason": reason,
                        "parent_issue_url": f"https://api.github.com/repos/o/r/issues/{parent}" if parent else None}
            if "/pulls/" in path and last.isdigit():
                return {"number": int(last), "body": " ".join(f"Fixes #{c}" for c in closes)}
            return []
        cwd = _os.getcwd()
        _os.chdir(d)
        try:
            with mock.patch.object(ticket_guard, "gh", side_effect=gh), \
                    mock.patch.object(ticket_guard, "_issue_is_slice_epic", side_effect=lambda repo, n: n == 70), \
                    mock.patch.object(ticket_guard, "_landed_pull", side_effect=lambda repo, n: landing), \
                    mock.patch.object(ticket_guard, "_valid_return", side_effect=lambda text, path: _yaml.safe_load(text)):
                return ticket_guard.completed_evidence_problems(
                    "o/r", issue, {"pull_requests": [174], "returns": [".migration/returns/173.afs-migrator.yaml"]},
                    notice=lambda m: None)
        finally:
            _os.chdir(cwd)

    def test_a_ticket_is_proven_by_its_continuations_passing_return(self):
        self.assertEqual(self.evidence(), [])

    def test_two_levels_down_counts_too(self):
        ret = self.RET.replace("o/r#173", "o/r#161")
        self.assertEqual(self.evidence(issue=132, closes=(161,), ret=ret), [])

    def test_a_pr_closing_a_continuation_below_the_lower_end_counts(self):
        """#95 → #120 (the return names #120), landed by PR #124, which closes #123, a sub-issue of #120."""
        ret = self.RET.replace("o/r#173", "o/r#120")
        self.assertEqual(self.evidence(issue=95, closes=(123,), ret=ret), [])
        self.assertTrue(self.evidence(issue=95, closes=(123,), ret=ret, states={123: ("closed", "not_planned")}))

    def test_an_open_link_in_the_chain_breaks_it(self):
        self.assertTrue(self.evidence(states={173: ("open", None)}))

    def test_the_pr_must_close_the_continuation(self):
        self.assertTrue(self.evidence(closes=(999,)))

    def test_an_unrelated_ticket_is_not_proven(self):
        self.assertTrue(self.evidence(issue=180))

    def test_a_ledger_only_characterizer_return_passes(self):
        doc = {"role": "afs-characterizer", "ticket": "166", "suite": None, "ledger_updated": ["books.create.get"],
               "quirk_tickets": []}
        self.assertIsNone(ticket_guard._role_outcome_problem(doc))
        self.assertIsNotNone(ticket_guard._role_outcome_problem(dict(doc, ledger_updated=[])))
        self.assertIsNotNone(ticket_guard._role_outcome_problem(dict(doc, handoff=".migration/handoffs/166.md")))
        self.assertIsNotNone(ticket_guard._role_outcome_problem(dict(doc, suite={"cases": 3, "passing": 1})))


class GhCacheTest(unittest.TestCase):
    """M7: reconcile_epic fetched the same issues and PRs thousands of times, one gh process each."""

    def test_a_get_is_fetched_once_and_a_write_empties_the_cache(self):
        calls = []

        def run(cmd, input=None, capture_output=True, text=True):
            calls.append(cmd)
            return mock.Mock(returncode=0, stdout='{"number": 1, "labels": []}', stderr="")
        ticket_guard._GET_CACHE.clear()
        with mock.patch.object(ticket_guard.subprocess, "run", side_effect=run):
            first = ticket_guard.gh("repos/o/r/issues/1")
            first["labels"].append("mutated by a caller")
            self.assertEqual(ticket_guard.gh("repos/o/r/issues/1"), {"number": 1, "labels": []})
            self.assertEqual(len(calls), 1, "the second GET is served from the cache, unmutated")
            ticket_guard.gh("repos/o/r/issues/1", "-X", "PATCH", data={"state": "open"})
            ticket_guard.gh("repos/o/r/issues/1")
            self.assertEqual(len(calls), 3, "a write empties the cache, so the next GET is fresh")
        ticket_guard._GET_CACHE.clear()


class RoleTicketClosesTest(unittest.TestCase):
    """M7 (adopt#28): `afs-merge work` closes a role PR's return ticket (#425); the as-if-merged reconciliation must
    count it too, or a PR without `Closes #N` fails a check its merge would satisfy."""

    def run_with(self, base="main", status="added", issue=None, issue_ref="o/r#15"):
        import base64
        issue = issue if issue is not None else {"state": "open", "parent_issue_url": "https://x/issues/4"}
        content = base64.b64encode(f"role: afs-program-orchestrator\nissue: {issue_ref}\n".encode()).decode()

        def gh(endpoint, *a, **k):
            if endpoint == "repos/o/r":
                return {"default_branch": "main"}
            if "/files?" in endpoint:
                return [{"filename": ".migration/returns/ABR-304.afs-program-orchestrator.yaml", "status": status},
                        {"filename": ".migration/ledger/book.read.yaml", "status": "modified"}]
            if "/contents/" in endpoint:
                return {"content": content}
            if endpoint == "repos/o/r/issues/15":
                return issue
            raise AssertionError(endpoint)
        with mock.patch.object(ticket_guard, "gh", side_effect=gh):
            return ticket_guard.role_ticket_closes("o/r", {"number": 28, "base": {"ref": base}, "head": {"sha": "abc"}})

    def test_the_returns_ticket_counts(self):
        self.assertEqual(self.run_with(), {15})

    def test_not_into_the_default_branch_or_not_added_or_another_repo(self):
        self.assertEqual(self.run_with(base="afs/acceptance"), set())
        self.assertEqual(self.run_with(status="modified"), set())
        self.assertEqual(self.run_with(issue_ref="other/r#15"), set())

    def test_an_epic_closed_issue_or_one_with_open_sub_issues_does_not(self):
        self.assertEqual(self.run_with(issue={"state": "open"}), set())
        self.assertEqual(self.run_with(issue={"state": "closed", "parent_issue_url": "x"}), set())
        self.assertEqual(self.run_with(issue={"state": "open", "parent_issue_url": "x",
                                              "sub_issues_summary": {"total": 2, "completed": 1}}), set())


class ContinuationDepthTest(unittest.TestCase):
    """M7 stand-in #311: the slice Auditor's return names #318, a continuation of #314, itself a continuation of
    #311; a chain more than one continuation deep failed for its root ticket."""
    PARENTS = {318: 314, 314: 311, 311: 211, 211: None, 400: 211}

    def test_a_return_written_by_a_deeper_continuation_belongs_to_the_root(self):
        with mock.patch.object(ticket_guard, "_parent_issue_number", side_effect=lambda r, n: self.PARENTS.get(n)):
            self.assertTrue(ticket_guard._is_ancestor("o/r", 311, 318))
            self.assertFalse(ticket_guard._is_ancestor("o/r", 311, 400), "a sibling isn't a descendant")
            got = ticket_guard._parent_ticket_attribution(
                "o/r", 311, ".migration/returns/bookcatalog-data.afs-auditor.yaml", {"issue": "o/r#318"})
        self.assertEqual(got, (False, False, []), "handed to the continuation route, not refused")


class ContinuationTreeTest(unittest.TestCase):
    """M7 stand-in #312: #311 → #314 → #318 and #311 → #327; the return file's final owner is #327's PR."""
    PARENTS = {318: 314, 314: 311, 327: 311, 311: 211, 211: None, 400: 211, 401: 400}

    def test_continuations_under_one_ticket_are_one_tree_but_not_across_the_epic(self):
        with mock.patch.object(ticket_guard, "_parent_issue_number", side_effect=lambda r, n: self.PARENTS.get(n)), \
                mock.patch.object(ticket_guard, "_issue_is_slice_epic", side_effect=lambda r, n: n == 211):
            self.assertTrue(ticket_guard._same_ticket_tree("o/r", 318, 327), "uncle and nephew under #311")
            self.assertTrue(ticket_guard._same_ticket_tree("o/r", 314, 327), "siblings under #311")
            self.assertFalse(ticket_guard._same_ticket_tree("o/r", 318, 401), "only the epic in common")
            self.assertEqual(ticket_guard._ancestors("o/r", 318), [318, 314, 311, 211])
