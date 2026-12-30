"""afs-dispatch-cloud: a cloud dispatch is an issue assigned to Copilot with the role as its custom agent
(ADR-0110; M7: the orchestrator improvised `gh agent-task create`, so the Characterizer's PR had no issue)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
data = sys.stdin.read() if "--input" in a else ""
open(os.environ["GH_LOG"], "a").write(json.dumps({"argv": a, "data": json.loads(data) if data else None}) + "\n")
path = a[1] if a[0] == "api" else ""
if a[:2] == ["repo", "view"]:
    print("o/r")
elif path == "repos/o/r":
    print(json.dumps({"default_branch": "main"}))
elif path.startswith("repos/o/r/issues/70/sub_issues?") and os.environ.get("EXISTING"):
    print(json.dumps([{"number": 84, "id": 9084, "title": os.environ["EXISTING"], "state": "open"}]))
elif path == "repos/o/r/issues" and "POST" in a:
    print(json.dumps({"number": 81, "id": 9081}))
elif path.startswith("repos/o/r/pulls?"):
    print(json.dumps([{"number": 140, "body": "Fixes #139", "head": {"ref": "copilot/x"}}]))
elif path.startswith("repos/o/r/issues/") and path.count("/") == 4:
    n = int(path.rsplit("/", 1)[1])
    print(json.dumps({"number": n, "title": f"T-{n}", "body": "AFS-SCOPE: src/\n",
                      "assignees": [{"login": "Copilot"}] if n == 131 else []}))
else:
    print("{}")
'''


def load_dispatch():
    import importlib.machinery, importlib.util
    loader = importlib.machinery.SourceFileLoader("afs_dispatch_cloud", str(ROOT / "tools/afs-dispatch-cloud"))
    spec = importlib.util.spec_from_loader("afs_dispatch_cloud", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class DispatchCloud(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        (self.d / "gh").write_text(FAKE_GH)
        (self.d / "gh").chmod(0o755)
        self.log = self.d / "gh.log"

    def run_d(self, *args, **extra):
        env = dict(os.environ, PATH=f"{self.d}:{os.environ['PATH']}", GH_LOG=str(self.log), **extra)
        r = subprocess.run([sys.executable, str(ROOT / "tools/afs-dispatch-cloud"), *args], capture_output=True,
                           text=True, env=env, cwd=self.d)
        calls = [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []
        return r, calls

    def test_an_existing_issue_is_assigned_with_the_role_as_custom_agent(self):
        r, calls = self.run_d("characterizer", "--issue", "70")
        self.assertEqual(r.returncode, 0, r.stderr)
        assign = next(c for c in calls if c["argv"][1].endswith("/assignees"))
        self.assertEqual(assign["argv"][1], "repos/o/r/issues/70/assignees")
        self.assertEqual(assign["data"]["assignees"], ["copilot-swe-agent[bot]"])
        self.assertEqual(assign["data"]["agent_assignment"]["custom_agent"], "afs-characterizer")
        self.assertEqual(assign["data"]["agent_assignment"]["base_branch"], "main")
        self.assertIn("AFS-RESULT tool=dispatch-cloud role=afs-characterizer issue=70 base=main", r.stdout)

    def test_with_a_parent_the_ticket_is_opened_and_linked_first(self):
        body = self.d / "body.md"
        body.write_text("Characterize the write flows.\n\nAFS-SCOPE: .migration/characterization/\n")
        r, calls = self.run_d("afs-characterizer", "--parent", "70", "--title", "Characterize writes",
                              "--body-file", str(body), "--base", "feature")
        self.assertEqual(r.returncode, 0, r.stderr)
        paths = [c["argv"][1] for c in calls if c["argv"][0] == "api"]
        self.assertLess(paths.index("repos/o/r/issues"), paths.index("repos/o/r/issues/70/sub_issues"))
        link = next(c for c in calls if c["argv"][1] == "repos/o/r/issues/70/sub_issues")
        self.assertEqual(link["data"], {"sub_issue_id": 9081})
        assign = next(c for c in calls if c["argv"][1] == "repos/o/r/issues/81/assignees")
        self.assertEqual(assign["data"]["agent_assignment"]["base_branch"], "feature")

    def test_a_session_stacked_on_an_open_pr_is_a_sub_issue_of_the_issue_it_closes(self):
        """M7 stand-in #296: continuations opened with the ticket as parent were siblings, and the fold refused."""
        body = self.d / "body.md"
        body.write_text("Continue.\n\nAFS-SCOPE: .migration/characterization/\n")
        r, calls = self.run_d("afs-characterizer", "--parent", "70", "--title", "Continue", "--body-file", str(body),
                              "--base", "copilot/x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("open PR #140, which closes #139; open the new ticket under that issue (--parent 139)", r.stderr)
        self.assertFalse([c for c in calls if c["argv"][1] == "repos/o/r/issues"], "nothing opened")
        r, calls = self.run_d("afs-characterizer", "--parent", "139", "--title", "Continue", "--body-file", str(body),
                              "--base", "copilot/x")
        self.assertNotIn("refused", r.stderr)

    def test_a_new_sub_issue_declares_the_ticket_it_inherits(self):
        """M7 stand-in #308: a Verifier issue named BCD-102 only in prose, and its journal was written as `308`."""
        body = self.d / "body.md"
        body.write_text("Verify the work.\n\nAFS-SCOPE: .migration/evidence/\n")
        r, calls = self.run_d("afs-verifier", "--parent", "70", "--title", "Verify it", "--body-file", str(body))
        self.assertEqual(r.returncode, 0, r.stderr)
        posted = next(c for c in calls if c["argv"][1] == "repos/o/r/issues" and c["data"])["data"]["body"]
        self.assertTrue(posted.startswith("**Ticket:** `T-70`. **Role:** `afs-verifier`."), posted[:120])
        body.write_text("**Ticket:** `BCD-102`\n\nVerify.\n\nAFS-SCOPE: .migration/evidence/\n")
        self.log.unlink()
        r, calls = self.run_d("afs-verifier", "--parent", "70", "--title", "Verify it", "--body-file", str(body))
        posted = next(c for c in calls if c["argv"][1] == "repos/o/r/issues" and c["data"])["data"]["body"]
        self.assertTrue(posted.startswith("**Ticket:** `BCD-102`"), "an explicit line is kept as written")

    def test_a_continuation_inherits_its_parents_scope(self):
        """WSL on stand-in #324: a continuation of an operator fix ticket (in no plan) was refused for no scope."""
        body = self.d / "body.md"
        body.write_text("Continue the work.\n")
        r, calls = self.run_d("afs-characterizer", "--parent", "70", "--title", "Continue", "--body-file", str(body))
        self.assertEqual(r.returncode, 0, r.stderr)
        posted = next(c for c in calls if c["argv"][1] == "repos/o/r/issues" and c["data"])["data"]["body"]
        self.assertIn("## Scope (inherited from the parent ticket)\nAFS-SCOPE: src/", posted)
        r, calls = self.run_d("afs-reviewer", "--parent", "70", "--title", "Look", "--body-file", str(body))
        posted = [c for c in calls if c["argv"][1] == "repos/o/r/issues" and c["data"]]
        self.assertTrue(all("inherited from" not in c["data"]["body"] for c in posted[-1:]), "only writers")

    def test_a_scope_is_never_inherited_from_an_epic_or_another_ticket(self):
        """WSL on #511: the walk climbed past a plan ticket into its slice epic's nine scope lines."""
        mod = load_dispatch()
        issues = {
            90: {"title": "BCR-101 · continue", "body": "**Ticket:** `BCR-101`.\n", "parent_issue_url": ".../89"},
            89: {"title": "BCR-101: build it", "body": "- **Files**\n  - `src/A.cs`\n  - `tests/A.cs`\n",
                 "parent_issue_url": ".../70"},
            70: {"title": "Slice: write", "body": "AFS-SCOPE: src/\nAFS-SCOPE: docs/\n"},
            91: {"title": "BCR-102 · other", "body": "**Ticket:** `BCR-102`.\n", "parent_issue_url": ".../70"},
        }
        mod.gh = lambda path, **k: issues.get(int(path.rsplit("/", 1)[-1]), {})
        self.assertEqual(mod.inherited_scope("o/r", 90, "BCR-101"), ["AFS-SCOPE: src/A.cs", "AFS-SCOPE: tests/A.cs"])
        self.assertEqual(mod.inherited_scope("o/r", 91, "BCR-102"), [], "the epic's scope isn't this ticket's")
        issues[89]["body"] += "AFS-SCOPE: .migration/spec/x/\n"
        self.assertEqual(mod.inherited_scope("o/r", 90, "BCR-101"),
                         ["AFS-SCOPE: src/A.cs", "AFS-SCOPE: tests/A.cs", "AFS-SCOPE: .migration/spec/x/"])

    def test_a_retry_after_a_partial_failure_reuses_the_ticket(self):
        # M7: a 502 on the sub-issue POST came after GitHub had created and linked adopt#84
        body = self.d / "body.md"
        body.write_text("Characterize the write flows.\n\nAFS-SCOPE: .migration/characterization/\n")
        r, calls = self.run_d("afs-characterizer", "--parent", "70", "--title", "Characterize writes",
                              "--body-file", str(body), EXISTING="Characterize writes")
        self.assertEqual(r.returncode, 0, r.stderr)
        posts = [c["argv"][1] for c in calls if "POST" in c["argv"]]
        self.assertNotIn("repos/o/r/issues", posts)                       # no second ticket
        self.assertNotIn("repos/o/r/issues/70/sub_issues", posts)         # already linked
        self.assertIn("repos/o/r/issues/84/assignees", posts)
        self.assertIn("#84 already exists for this title", r.stdout)

    def test_an_issue_copilot_already_has_is_refused_with_the_sub_issue_command(self):
        r, calls = self.run_d("afs-migrator", "--issue", "131")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("#131 already has a Copilot session", r.stderr)
        self.assertIn("--parent 131", r.stderr)
        self.assertIn("--base <the default branch: no open PR carries its work>", r.stderr)
        r, _ = self.run_d("afs-migrator", "--issue", "139")
        self.assertIn("open PR #140, head `copilot/x`", r.stderr)
        self.assertIn("--base copilot/x", r.stderr)
        self.assertFalse([c for c in calls if c["argv"][1].endswith("/assignees")])

    def test_exactly_one_of_issue_or_parent(self):
        r, _ = self.run_d("afs-characterizer")
        self.assertNotEqual(r.returncode, 0)



class RefusesBrokenTickets(unittest.TestCase):
    """M7: continuations were dispatched onto a base without the handoff they named."""
    run_d = DispatchCloud.run_d

    def setUp(self):
        DispatchCloud.setUp(self)
        g = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd or self.d, check=True, capture_output=True)
        bare = self.d / "origin.git"
        g("init", "-q", "--bare", "-b", "main", str(bare))
        g("init", "-q", "-b", "main")
        g("config", "user.email", "t@e"); g("config", "user.name", "t")
        (self.d / "README.md").write_text("x")
        g("add", "README.md"); g("commit", "-qm", "base")
        g("remote", "add", "origin", str(bare)); g("push", "-q", "origin", "main")

    def test_a_ticket_naming_a_handoff_the_base_lacks_is_refused_before_anything_is_opened(self):
        body = self.d / "body.md"
        body.write_text("Continue from `.migration/handoffs/101.md`.\n")
        r, calls = self.run_d("afs-characterizer", "--parent", "95", "--title", "t", "--body-file", str(body),
                              "--base", "main")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("MISSING .migration/handoffs/101.md", r.stdout + r.stderr)
        self.assertFalse([c for c in calls if c["argv"][0] == "api" and "POST" in c["argv"]])


if __name__ == "__main__":
    unittest.main()


import importlib.machinery as _m
import importlib.util as _u
_l = _m.SourceFileLoader("afs_dispatch_cloud", str(ROOT / "tools/afs-dispatch-cloud"))
DC = _u.module_from_spec(_u.spec_from_loader("afs_dispatch_cloud", _l))
_l.exec_module(DC)


class ScopeTest(unittest.TestCase):
    """M7 (adopt#48): an Auditor's gap ticket had no plan entry and no `AFS-SCOPE:` line; the Migrator stopped."""

    def test_a_writer_needs_a_plan_ticket_or_scope_lines(self):
        mod = DC
        ids = {"ABW-302", "ABR-301"}
        with self.assertRaises(SystemExit) as e:
            mod.scope_ok("afs-migrator", "ABW: Isolate JSON binding errors", "## What\nrefactor", ids)
        self.assertIn("no approved scope", str(e.exception))
        mod.scope_ok("afs-migrator", "ABW-302: Verify adopted book writes", "", ids)
        mod.scope_ok("afs-migrator", "ABW: Isolate", "AFS-SCOPE: src/BookCatalog.Functions/BookMutations.cs\n", ids)
        mod.scope_ok("afs-verifier", "Verify ABW-302 (PR #41)", "", ids)
        mod.scope_ok("afs-auditor", "anything", "", ids)
        with self.assertRaises(SystemExit):
            mod.scope_ok("afs-characterizer", "Reconcile optional fields", "mentions AFS-SCOPE: inline only", ids)


class MapTest(unittest.TestCase):
    """M7: the Planner was dispatched on both M7 repos with no decision map."""

    def test_the_planner_needs_a_wayfinder_map(self):
        from unittest import mock
        with mock.patch.object(DC, "gh", return_value=[]):
            with self.assertRaises(SystemExit) as e:
                DC.map_ok("afs-planner", "o/r")
            self.assertIn("no `wayfinder:map` issue", str(e.exception))
            DC.map_ok("afs-migrator", "o/r")
        with mock.patch.object(DC, "gh", return_value=[{"number": 3}]):
            DC.map_ok("afs-planner", "o/r")
