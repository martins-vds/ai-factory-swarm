"""ADR-0047: afs-merge merges agent PRs only the safe way, and refuses the ways that went wrong."""
import importlib.machinery
import importlib.util
import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader("afs_merge", str(ROOT / "tools" / "afs-merge"))
_spec = importlib.util.spec_from_loader("afs_merge", _loader)
am = importlib.util.module_from_spec(_spec)
_loader.exec_module(am)

REPO = "o/t"


class FakeGitHub:
    def __init__(self, pr, open_prs=(), checks=(("Gates", "success"), (am.VERIFIED, "success")), runs=()):
        self.pr, self.open, self.checks, self.runs, self.merged = pr, list(open_prs), checks, list(runs), []
        self.parents = {}

    def api(self, path, method="GET", fields=None):
        if method == "PUT":
            self.merged.append((path, fields))
            return {"merged": True}
        if path == f"repos/{REPO}":
            return {"default_branch": "main"}
        if path.startswith(f"repos/{REPO}/pulls/"):
            return self.pr
        if path.startswith(f"repos/{REPO}/issues/"):
            return {"parent_issue_url": f"https://api.github.com/repos/{REPO}/issues/{self.parents.get(int(path.rsplit('/', 1)[1]), '')}"}
        if "/check-runs" in path:
            return {"check_runs": [{"name": n, "status": "completed" if c else "in_progress", "conclusion": c}
                                   for n, c in self.checks]}
        if "/actions/runs" in path:
            return {"workflow_runs": self.runs}
        raise AssertionError(path)

    def paged(self, path):
        return self.open


def pr(n=5, base="main", head="w", draft=False, state="open", body=""):
    return {"number": n, "state": state, "draft": draft, "base": {"ref": base}, "head": {"ref": head, "sha": "abc"},
            "body": body}


class AfsMergeTest(unittest.TestCase):
    def run_merge(self, fake, kind="work"):
        am.api, am.paged = fake.api, fake.paged
        try:
            merge = {"work": am.merge_work, "verifier": am.merge_verifier, "recordings": am.merge_recordings,
                     "continuation": am.merge_continuation}[kind]
            return merge(REPO, 5, dry_run=True) if kind != "work" else merge(REPO, 5), None
        except am.Refused as e:
            return None, str(e)

    def test_a_green_work_pr_merges_through_the_merge_api(self):
        fake = FakeGitHub(pr())
        out, err = self.run_merge(fake)
        self.assertIsNone(err)
        self.assertEqual(fake.merged[0][0], f"repos/{REPO}/pulls/5/merge")
        self.assertNotIn("merge-async", fake.merged[0][0])

    def test_a_stacked_work_pr_is_refused(self):
        out, err = self.run_merge(FakeGitHub(pr(base="other")))
        self.assertIn("it is stacked", err)

    def test_a_pr_with_prs_stacked_on_it_is_refused(self):
        # Synthetic #123: the bottom of a stack merged while a PR sat on it.
        out, err = self.run_merge(FakeGitHub(pr(), open_prs=[pr(n=6, base="w", head="v")]))
        self.assertIn("#6", err)

    def test_drafts_red_or_running_checks_and_waiting_runs_are_refused(self):
        self.assertIn("draft", self.run_merge(FakeGitHub(pr(draft=True)))[1])
        self.assertIn("not green", self.run_merge(FakeGitHub(pr(), checks=(("Gates", "failure"),)))[1])
        self.assertIn("still running", self.run_merge(FakeGitHub(pr(), checks=(("Gates", None),)))[1])
        runs = [{"id": 1, "name": "AFS harness check", "conclusion": "action_required", "status": "completed"}]
        refused = self.run_merge(FakeGitHub(pr(), runs=runs))[1]
        self.assertIn("approval", refused)
        self.assertIn("`gh run rerun 1`", refused)        # M7: the approve endpoint is for fork PRs only
        two = runs + [{"id": 3, "name": "AFS human sign-off", "conclusion": "action_required", "status": "completed"}]
        self.assertIn("`gh run rerun 1`; `gh run rerun 3`", self.run_merge(FakeGitHub(pr(), runs=two))[1])  # one id each
        later = runs + [{"id": 2, "name": "AFS harness check", "conclusion": "success", "status": "completed"}]
        self.assertIsNone(self.run_merge(FakeGitHub(pr(), runs=later))[1])

    def test_a_draft_whose_continuations_finished_is_marked_ready_and_merged(self):
        """M7 #180: its session handed off, two continuations merged into its branch, every check was green, and
        `afs-merge work` refused only because the PR was still a draft."""
        class Finished(FakeGitHub):
            def paged(self, path):
                if "state=closed" in path:
                    return [dict(pr(n=7, base="w", head="c"), merged_at="2026-12-26T07:03:09Z"),
                            dict(pr(n=8, base="w", head="d"), merged_at=None)]         # closed unmerged: no
                return self.open
        ready = []
        real = am.subprocess.run
        am.subprocess.run = lambda cmd, **k: ready.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", "")
        try:
            fake = Finished(pr(draft=True))
            out, err = self.run_merge(fake)
            self.assertIsNone(err)
            self.assertEqual(ready, [["gh", "pr", "ready", "5", "--repo", REPO]])
            self.assertEqual(fake.merged[0][0], f"repos/{REPO}/pulls/5/merge")
            ready.clear()
            out, err = self.run_merge(Finished(pr(draft=True), checks=(("Gates", "failure"),)))
            self.assertIn("not green", err)
            self.assertEqual(ready, [], "never marked ready with a red check")
        finally:
            am.subprocess.run = real

    def test_the_verified_merge_check_must_be_green(self):
        err = self.run_merge(FakeGitHub(pr(), checks=(("Gates", "success"), (am.VERIFIED, "skipped"))))[1]
        self.assertIn("verified", err)

    def test_a_verifier_pr_must_target_an_open_work_branch(self):
        self.assertIn("targets `main`", self.run_merge(FakeGitHub(pr()), "verifier")[1])
        self.assertIn("isn't the head", self.run_merge(FakeGitHub(pr(base="w2")), "verifier")[1])


class RecordingsMergeTest(AfsMergeTest):
    """M7: the record workflow ran on the Characterizer's branch; its PR (#84) sat on #83 with no way in."""

    def test_a_recordings_pr_merges_into_the_characterizers_open_branch(self):
        fake = FakeGitHub(pr(base="copilot/characterize", head="afs/recordings-51680854183"),
                          open_prs=[pr(n=83, base="main", head="copilot/characterize")])
        out, err = self.run_merge(fake, "recordings")
        self.assertIsNone(err)
        self.assertIn("would merge into `copilot/characterize` (work PR #83)", out)

    def test_only_record_workflow_prs_and_never_onto_the_default_branch(self):
        self.assertIn("isn't the record workflow's PR",
                      self.run_merge(FakeGitHub(pr(base="w", head="copilot/x")), "recordings")[1])
        err = self.run_merge(FakeGitHub(pr(base="main", head="afs/recordings-1")), "recordings")[1]
        self.assertIn("afs-merge work", err)

    def test_work_mode_points_a_stacked_recordings_pr_at_the_recordings_mode(self):
        err = self.run_merge(FakeGitHub(pr(base="copilot/characterize", head="afs/recordings-1")))[1]
        self.assertIn("afs-merge recordings", err)


class ContinuationMergeTest(AfsMergeTest):
    """M7: the Characterizer's continuation (#87, Fixes #86, a sub-issue of #82) sat on #83 (Fixes #82)."""

    def fake(self, body, parents):
        f = FakeGitHub(pr(base="copilot/characterize", head="copilot/finish", body=body),
                       open_prs=[pr(n=83, head="copilot/characterize", body="Fixes #82")])
        f.parents = parents
        return f

    def test_a_sub_issues_pr_merges_into_the_work_branch(self):
        out, err = self.run_merge(self.fake("Fixes #86", {86: 82}), "continuation")
        self.assertIsNone(err)
        self.assertIn("would merge into `copilot/characterize` (work PR #83)", out)

    def test_after_merging_it_closes_the_sub_issue(self):
        f = self.fake("Fixes #86", {86: 82})
        calls = []
        orig_api = f.api

        def api(path, method="GET", fields=None):
            calls.append((method, path, fields))
            if method in ("POST", "PATCH"):
                return {}
            if path == f"repos/{REPO}/issues/86":
                return {"state": "open", "parent_issue_url": f"https://api.github.com/repos/{REPO}/issues/82"}
            return orig_api(path, method, fields)
        am.api, am.paged = api, f.paged
        self.addCleanup(setattr, am, "git", am.git)
        am.git = lambda *a, check=True: subprocess.CompletedProcess(a, 0, "", "")
        out = am.merge_continuation(REPO, 5)
        self.assertIn("closed #86", out)
        self.assertIn(("PATCH", f"repos/{REPO}/issues/86", {"state": "closed", "state_reason": "completed"}), calls)

    def test_it_refuses_the_ticket_itself_an_unrelated_issue_or_none(self):
        self.assertIn("the work ticket itself", self.run_merge(self.fake("Fixes #82", {}), "continuation")[1])
        self.assertIn("isn't a sub-issue", self.run_merge(self.fake("Fixes #90", {90: 70}), "continuation")[1])
        self.assertIn("closes no issue", self.run_merge(self.fake("", {}), "continuation")[1])


class LatestRunTest(unittest.TestCase):
    """M7: a check cancelled by a re-trigger on the same head, then green, must not block the merge."""

    def test_a_superseded_cancelled_run_doesnt_count_but_a_latest_failure_does(self):
        runs = [{"id": 1, "name": "Gates", "status": "completed", "conclusion": "cancelled", "started_at": "04:39:28"},
                {"id": 2, "name": "Gates", "status": "completed", "conclusion": "success", "started_at": "04:39:42"},
                {"id": 3, "name": "Ticket", "status": "completed", "conclusion": "success", "started_at": "04:39:28"},
                {"id": 4, "name": "Ticket", "status": "completed", "conclusion": "failure", "started_at": "04:42:55"}]
        latest = {r["name"]: r["conclusion"] for r in am.latest_runs(runs)}
        self.assertEqual(latest, {"Gates": "success", "Ticket": "failure"})


class StackBottomTest(unittest.TestCase):
    """M7: GitHub refused the synchronous merge of #83 ("Merging stacked PRs via this endpoint is not supported")
    after a continuation PR stacked on it had merged into it."""

    def fake(self, results):
        calls = []

        def api(path, method="GET", fields=None):
            calls.append((method, path, fields))
            if path == f"repos/{REPO}":
                return {"default_branch": "main"}
            if path.endswith("/pulls/5") and method == "GET":
                return pr()
            if "/check-runs" in path:
                return {"check_runs": [{"name": n, "status": "completed", "conclusion": "success"}
                                       for n in ("Gates", am.VERIFIED)]}
            if "/actions/runs" in path:
                return {"workflow_runs": []}
            if path.endswith("/merge") and method == "PUT":
                raise RuntimeError("gh api PUT x: gh: " + am.STACKED_REFUSAL + ". Use the asynchronous merge endpoint instead. (HTTP 403)")
            if path.endswith("/merge-async") and method == "PUT":
                return {"status": "pending", "details": {"uuid": "u-1"}}
            if "/merge-async/u-1" in path:
                return results.pop(0)
            raise AssertionError(path)
        am.api, am.paged = api, lambda path: []
        return calls

    def test_a_refused_stacked_bottom_merges_through_the_async_api_pinned_to_its_head(self):
        calls = self.fake([{"status": "merged", "details": {"sha": "m"}}])
        out = am.merge_work(REPO, 5)
        self.assertIn("merged into `main` (async merge API", out)
        put = next(c for c in calls if c[1].endswith("/merge-async"))
        self.assertEqual(put[2], {"merge_method": "merge", "merge_action": "direct_merge", "sha": "abc"})

    def test_it_polls_until_merged(self):
        self.fake([{"status": "pending"}, {"status": "pending"}, {"status": "merged"}])
        self.assertIn("merged", am.merge_stack_bottom(REPO, 5, "abc", "main", sleep=lambda s: None))

    def test_a_failed_async_merge_is_refused_with_its_message(self):
        self.fake([{"status": "failed", "details": {"message": "head moved"}}])
        with self.assertRaises(am.Refused) as e:
            am.merge_stack_bottom(REPO, 5, "abc", "main", sleep=lambda s: None)
        self.assertIn("ended `failed`: head moved", str(e.exception))


class RoleTicketCloseTest(unittest.TestCase):
    """M7 (adopt #5, #7, #9): role PRs merged without `Closes #N`, so their tickets stayed open."""

    def fake(self, body="", returns=(("9.afs-planner.yaml", "issue: o/t#9\n", "added"),), issue=None):
        import base64
        self.calls = []
        files = [{"filename": f".migration/returns/{n}", "status": st} for n, _, st in returns]
        files.append({"filename": ".migration/plan/x.md", "status": "added"})
        content = {f".migration/returns/{n}": c for n, c, _ in returns}
        issue = issue or {"state": "open", "parent_issue_url": f"https://api.github.com/repos/{REPO}/issues/4"}

        def api(path, method="GET", fields=None):
            self.calls.append((method, path, fields))
            if method == "PUT":
                return {"merged": True}
            if path == f"repos/{REPO}":
                return {"default_branch": "main"}
            if path == f"repos/{REPO}/pulls/5":
                return pr(body=body)
            if "/contents/" in path:
                name = path.split("/contents/")[1].split("?")[0]
                return {"content": base64.b64encode(content[name].encode()).decode()}
            if path.startswith(f"repos/{REPO}/issues/"):
                return issue
            if "/check-runs" in path:
                return {"check_runs": [{"name": n, "status": "completed", "conclusion": "success"}
                                       for n in ("Gates", am.VERIFIED)]}
            if "/actions/runs" in path:
                return {"workflow_runs": []}
            raise AssertionError(path)
        am.api = api
        am.paged = lambda path: files if path.endswith("/files") else []

    def closed(self):
        return [c[1] for c in self.calls if c[0] == "PATCH"]

    def test_the_ticket_its_return_names_is_closed(self):
        self.fake()
        out = am.merge_work(REPO, 5)
        self.assertIn("closed #9 (named by its return)", out)
        self.assertEqual(self.closed(), [f"repos/{REPO}/issues/9"])

    def test_a_ticket_the_body_closes_or_a_modified_return_or_another_repo_is_left(self):
        self.fake(body="Closes #9")
        am.merge_work(REPO, 5)
        self.assertEqual(self.closed(), [])
        self.fake(returns=(("9.afs-planner.yaml", "issue: o/t#9\n", "modified"),))
        am.merge_work(REPO, 5)
        self.assertEqual(self.closed(), [])
        self.fake(returns=(("9.afs-planner.yaml", "issue: other/repo#9\n", "added"),))
        am.merge_work(REPO, 5)
        self.assertEqual(self.closed(), [])

    def test_a_ticket_with_open_sub_issues_or_already_closed_is_left(self):
        self.fake(issue={"state": "open", "parent_issue_url": "x", "sub_issues_summary": {"total": 2, "completed": 1}})
        self.assertIn("left #9 open: open sub-issues or blockers, or an unfinished verdict", am.merge_work(REPO, 5))
        self.assertEqual(self.closed(), [])
        self.fake(issue={"state": "closed"})
        am.merge_work(REPO, 5)
        self.assertEqual(self.closed(), [])


    def test_a_return_naming_an_epic_closes_nothing(self):
        """WSL on #425: the Analyst's return names the epic, which has no sub-issues before the Planner runs; an
        accepted slice's return names the epic while a later slice is still unpublished."""
        for summary in (None, {"total": 0, "completed": 0}, {"total": 6, "completed": 6}):
            self.fake(returns=(("4.afs-analyst.yaml", "issue: o/t#4\n", "added"),),
                      issue={"state": "open", "sub_issues_summary": summary})
            self.assertNotIn("closed", am.merge_work(REPO, 5))
            self.assertEqual(self.closed(), [])


if __name__ == "__main__":
    unittest.main()


class FoldInWorktreeTest(unittest.TestCase):
    """M7 (adopt#29): the fold checked out the work branch in the operator's clone; a session's leftover record
    aborted it, and `checkout -B` would reset their local branch."""

    def test_the_fold_leaves_the_operators_clone_untouched(self):
        import os
        import tempfile
        d = pathlib.Path(tempfile.mkdtemp())
        remote, clone = d / "remote.git", d / "clone"

        def g(*args, cwd=clone):
            return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, capture_output=True)
        for k, v in (("user.name", "t"), ("user.email", "t@e.x")):
            g("config", k, v)
        (clone / "a.txt").write_text("a")
        g("add", "a.txt"); g("commit", "-qm", "base"); g("push", "-q", "origin", "HEAD:refs/heads/main")
        g("push", "-q", "origin", "HEAD:refs/heads/afs/acc")
        g("checkout", "-q", "-b", "afs/acc-final")
        (clone / "b.txt").write_text("b")
        g("add", "b.txt"); g("commit", "-qm", "final"); g("push", "-q", "origin", "HEAD:refs/heads/afs/acc-final")
        g("fetch", "-q", "origin")
        g("checkout", "-q", "-b", "operator-work", "origin/main")
        (clone / ".migration").mkdir()
        (clone / ".migration/leftover.json").write_text("{}")          # the session's uncommitted record
        before = g("rev-parse", "HEAD")
        pr = {"number": 29, "state": "open", "base": {"ref": "afs/acc"}, "head": {"ref": "afs/acc-final", "sha": "x"}}
        saved = am.api, am.paged, am.checks_green
        am.api = lambda path, *a, **k: {"default_branch": "main"} if path == "repos/o/t" else pr
        am.paged = lambda path: [{"number": 28, "head": {"ref": "afs/acc"}}]
        am.checks_green = lambda repo, sha: None
        cwd = os.getcwd()
        os.chdir(clone)
        try:
            out = am.merge_verifier("o/t", 29, pr=pr)
        finally:
            os.chdir(cwd)
            am.api, am.paged, am.checks_green = saved
        self.assertEqual(out, "#29 merged into `afs/acc` (work PR #28)")
        log = subprocess.run(["git", "--git-dir", str(remote), "log", "--format=%s", "afs/acc"],
                             capture_output=True, text=True).stdout
        self.assertIn("Merge Verifier PR #29 into afs/acc", log)
        self.assertEqual(g("rev-parse", "--abbrev-ref", "HEAD"), "operator-work")
        self.assertEqual(g("rev-parse", "HEAD"), before)
        self.assertTrue((clone / ".migration/leftover.json").exists())
        self.assertEqual(g("worktree", "list").count("\n"), 0, "the throwaway worktree is removed")
