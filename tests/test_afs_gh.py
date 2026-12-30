"""afs-gh: in a local orchestrator session, `gh pr create` runs as the AFS GitHub App and the rest as the operator,
so the operator can approve the PRs the orchestrator opens (M7: stand-in #53 could never be signed off)."""
import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

FAKE_GH = '#!/bin/sh\necho "gh $* token=${GH_TOKEN:-none}"\n'


class Wrapper(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.gh = self.d / "gh"
        self.gh.write_text(FAKE_GH)
        self.gh.chmod(0o755)

    def run_gh(self, *args, **env_extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("GH_TOKEN", "GITHUB_TOKEN", "AFS_APP_TOKEN", "AFS_APP_CLIENT_ID", "AFS_APP_PRIVATE_KEY_FILE")}
        env.update(AFS_REAL_GH=str(self.gh), **env_extra)
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-gh"), *args], capture_output=True, text=True,
                              env=env)

    def test_only_pr_create_runs_as_the_app(self):
        r = self.run_gh("pr", "create", "--repo", "o/r", "--title", "t", AFS_APP_TOKEN="app-token")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gh pr create --repo o/r --title t token=app-token", r.stdout)
        for args in (("issue", "create", "--title", "x"), ("pr", "merge", "53"), ("api", "user")):
            r = self.run_gh(*args, AFS_APP_TOKEN="app-token")
            self.assertIn("token=none", r.stdout, args)            # the operator's own gh login

    def test_issue_actions_run_as_the_app_only_with_issues_permission_and_never_assign(self):
        perms = {"AFS_APP_TOKEN": "app-token", "AFS_APP_PERMISSIONS": "issues=write,pull_requests=write"}
        for args in (("issue", "close", "33", "--comment", "done"), ("issue", "comment", "33", "-b", "x"),
                     ("issue", "create", "--title", "fix")):
            self.assertIn("token=app-token", self.run_gh(*args, **perms).stdout, args)
        for args in (("issue", "create", "--title", "t", "--assignee", "copilot"),
                     ("issue", "edit", "57", "--add-assignee=copilot"), ("issue", "list")):
            self.assertIn("token=none", self.run_gh(*args, **perms).stdout, args)
        r = self.run_gh("issue", "close", "33", AFS_APP_TOKEN="app-token")      # no Issues permission
        self.assertIn("token=none", r.stdout)
        self.assertIn("no Issues: Read and write permission", r.stderr)

    def test_an_issue_a_person_closed_isnt_reopened_by_the_session(self):
        """M7 run 56: the orchestrator reopened #167, which the operator had closed with a ruling after the prompt."""
        fake = self.d / "gh"
        fake.write_text('#!/bin/sh\nif [ "$1" = api ] && [ "$2" = repos/o/r/issues/167 ]; then echo "$FAKE_ISSUE"; '
                        'exit 0; fi\necho "gh $* token=${GH_TOKEN:-none}"\n')
        person = json.dumps({"state": "closed", "closed_at": "2026-12-25T22:20:52Z",
                             "closed_by": {"login": "martins-vds", "type": "User"}})
        for args in (("issue", "reopen", "167", "--repo", "o/r"),
                     ("issue", "reopen", "https://github.com/o/r/issues/167", "--repo", "o/r"),
                     ("api", "-X", "PATCH", "repos/o/r/issues/167", "-f", "state=open")):
            r = self.run_gh(*args, FAKE_ISSUE=person)
            self.assertEqual(r.returncode, 3, args)
            self.assertIn("closed by martins-vds", r.stderr)
            self.assertNotIn("token=", r.stdout, args)                   # never forwarded
        bot = json.dumps({"state": "closed", "closed_by": {"login": "agent-factory-swarm[bot]", "type": "Bot"}})
        r = self.run_gh("issue", "reopen", "167", "--repo", "o/r", FAKE_ISSUE=bot)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gh issue reopen 167", r.stdout)                   # an agent's own close may be undone
        r = self.run_gh("api", "-X", "PATCH", "repos/o/r/issues/167", "-f", "title=x", FAKE_ISSUE=person)
        self.assertIn("token=none", r.stdout)                            # not a reopen

    def test_pr_create_without_the_app_is_refused_with_the_reason(self):
        r = self.run_gh("pr", "create", "--repo", "o/r")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("can't be signed off by you", r.stderr)


class Launcher(unittest.TestCase):
    def test_the_shim_is_installed_only_with_the_app_configured(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_orchestrate", str(ROOT / "tools/afs-orchestrate"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_orchestrate", loader))
        loader.exec_module(mod)
        d = pathlib.Path(tempfile.mkdtemp())
        bin_ = d / "bin"
        bin_.mkdir()
        (bin_ / "gh").write_text(FAKE_GH)
        (bin_ / "gh").chmod(0o755)
        env = {"PATH": str(bin_)}
        mod.install_gh_shim(d / "home", env)
        self.assertEqual(env["PATH"], str(bin_))                    # not configured: a warning, no shim
        env = {"PATH": str(bin_), "AFS_APP_CLIENT_ID": "Iv1.x", "AFS_APP_PRIVATE_KEY_FILE": "/k.pem"}
        mod.install_gh_shim(d / "home", env)
        self.assertTrue(env["PATH"].startswith(str(d / "home/gh-shim")))
        self.assertEqual(env["AFS_REAL_GH"], str(bin_ / "gh"))
        self.assertIn("afs-gh", (d / "home/gh-shim/gh").read_text())


class Jwt(unittest.TestCase):
    def test_the_jwt_is_signed_rs256_with_openssl_for_the_client_id(self):
        import afs_app_token
        d = pathlib.Path(tempfile.mkdtemp())
        key = d / "k.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
        token = afs_app_token.jwt("Iv1.abc", key, now=1_700_000_000)
        head, body, sig = token.split(".")
        pad = lambda s: s + "=" * (-len(s) % 4)
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(head))), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(body))),
                         {"iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540, "iss": "Iv1.abc"})
        pub = d / "pub.pem"
        subprocess.run(["openssl", "rsa", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True)
        (d / "sig").write_bytes(base64.urlsafe_b64decode(pad(sig)))
        v = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(d / "sig")],
                           input=f"{head}.{body}".encode(), capture_output=True)
        self.assertEqual(v.returncode, 0, v.stderr)


if __name__ == "__main__":
    unittest.main()


def _git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


class SessionRecord(unittest.TestCase):
    """A PR the App opened is an agent PR, so the orchestrator commits its session record to it (ADR-0082)."""

    def setUp(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.remote, self.clone = d / "remote.git", d / "clone"
        _git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=d)
        _git("clone", "-q", str(self.remote), str(self.clone), cwd=d)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            _git("config", k, v, cwd=self.clone)
        (self.clone / "a.txt").write_text("a")
        _git("add", ".", cwd=self.clone)
        _git("commit", "-qm", "a", cwd=self.clone)
        _git("push", "-q", "origin", "HEAD:main", cwd=self.clone)
        _git("push", "-q", "origin", "HEAD:refs/heads/afs/x", cwd=self.clone)
        costs = self.clone / ".migration/costs"
        costs.mkdir(parents=True)
        (costs / "sess-1.json").write_text("{}")
        self.opened = self.clone.parent / "opened"
        self.opened.write_text("afs/x\n")
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_orchestrate2", str(ROOT / "tools/afs-orchestrate"))
        self.mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_orchestrate2", loader))
        loader.exec_module(self.mod)

    def test_the_record_is_committed_to_each_opened_branch_and_nothing_else(self):
        (self.clone / "other.txt").write_text("not mine")
        lines = self.mod.commit_session_records(self.clone, self.opened, 0)
        self.assertEqual(lines, ["committed .migration/costs/sess-1.json to afs/x"])
        files = _git("ls-tree", "-r", "--name-only", "afs/x", cwd=self.remote).split()
        self.assertEqual(sorted(files), [".migration/costs/sess-1.json", "a.txt"])
        self.assertEqual(_git("rev-parse", "--abbrev-ref", "HEAD", cwd=self.clone).strip(), "main")
        self.assertEqual(self.mod.commit_session_records(self.clone, self.opened, 0),
                         ["afs/x already has the session record"])

    def test_the_sessions_journal_and_finish_check_evidence_go_with_its_record(self):
        # M7: the orchestrator's journal stayed untracked in the clone and blocked the next session's check
        runs = self.clone / ".migration/evidence/runs"
        runs.mkdir(parents=True)
        (runs / "write-merge-handoff-70.md").write_text("journal")
        fc = self.clone / ".migration/evidence/finish-check"
        fc.mkdir(parents=True)
        (fc / "sess-1.json").write_text("[]")
        lines = self.mod.commit_session_records(self.clone, self.opened, 0)
        self.assertEqual(len(lines), 1, lines)
        files = _git("ls-tree", "-r", "--name-only", "afs/x", cwd=self.remote).split()
        self.assertIn(".migration/evidence/runs/write-merge-handoff-70.md", files)
        self.assertIn(".migration/evidence/finish-check/sess-1.json", files)

    def test_records_from_before_the_session_are_left(self):
        os.utime(self.clone / ".migration/costs/sess-1.json", (1, 1))
        self.assertEqual(self.mod.commit_session_records(self.clone, self.opened, 1000),
                         ["no session record to commit to afs/x"])

    def test_afs_gh_notes_the_branch_it_opened_a_pr_for(self):
        d = pathlib.Path(tempfile.mkdtemp())
        gh = d / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith("AFS_")}
        env.update(AFS_REAL_GH=str(gh), AFS_APP_TOKEN="t", AFS_HOME=str(d))
        for _ in range(2):
            r = subprocess.run([sys.executable, str(ROOT / "tools/afs-gh"), "pr", "create", "--head", "afs/x"],
                               capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((d / "opened-branches").read_text(), "afs/x\n")

    def test_a_resumed_session_adds_a_new_snapshot_instead_of_changing_its_record(self):
        costs = self.clone / ".migration/costs"
        (costs / "sess-1.json").write_text('{"session_id": "sess-1", "recorded_at": "2026-12-23T10:00:00Z"}')
        _git("add", ".migration", cwd=self.clone)
        _git("commit", "-qm", "earlier PR", cwd=self.clone)
        _git("push", "-q", "origin", "HEAD:refs/heads/afs/x", cwd=self.clone)
        (costs / "sess-1.json").write_text('{"session_id": "sess-1", "recorded_at": "2026-12-24T14:20:05.1230000+00:00"}')
        lines = self.mod.commit_session_records(self.clone, self.opened, 0)
        self.assertEqual(lines, ["committed .migration/costs/sess-1.20261224T142005Z.json to afs/x"])
        changed = _git("diff", "--name-status", "main", "afs/x", cwd=self.remote)
        self.assertIn("A\t.migration/costs/sess-1.20261224T142005Z.json", changed)
        self.assertNotIn("M\t", changed)
        self.assertEqual(self.mod.commit_session_records(self.clone, self.opened, 0),
                         ["afs/x already has the session record"])



class UpdatedBranches(SessionRecord):
    """M7 (adopt#10): a resumed session that pushed to a PR it opened earlier left its record uncommitted, silently."""

    def test_a_moved_app_pr_branch_gets_the_record(self):
        before = self.mod.remote_heads(self.clone)
        self.assertIn("afs/x", before)
        (self.clone / "b.txt").write_text("b")
        _git("add", "b.txt", cwd=self.clone)
        _git("commit", "-qm", "b", cwd=self.clone)
        _git("push", "-q", "origin", "HEAD:refs/heads/afs/x", cwd=self.clone)
        _git("push", "-q", "origin", "HEAD:refs/heads/copilot/y", cwd=self.clone)
        moved = self.mod.updated_app_branches(self.clone, before, None, app_branches={"afs/x"})
        self.assertEqual(moved, ["afs/x"], "a new branch or a non-App PR's isn't this session's")
        self.opened.write_text("")
        lines = self.mod.commit_session_records(self.clone, self.opened, 0, moved)
        self.assertEqual(lines, ["committed .migration/costs/sess-1.json to afs/x"])

    def test_an_unmoved_branch_or_no_app_pr_adds_nothing(self):
        before = self.mod.remote_heads(self.clone)
        self.assertEqual(self.mod.updated_app_branches(self.clone, before, None, app_branches={"afs/x"}), [])
        self.assertEqual(self.mod.updated_app_branches(self.clone, {}, None, app_branches={"afs/x"}), [])

    def test_records_with_no_branch_are_reported_not_dropped(self):
        self.opened.write_text("")
        lines = self.mod.commit_session_records(self.clone, self.opened, 0)
        self.assertEqual(len(lines), 1)
        self.assertIn("not committed to a PR", lines[0])
        self.assertIn(".migration/costs/sess-1.json", lines[0])

    def test_app_pr_branches_keeps_only_the_apps_prs(self):
        d = pathlib.Path(tempfile.mkdtemp())
        gh = d / "gh"
        gh.write_text("#!/bin/sh\necho '" + json.dumps([
            {"headRefName": "afs/x", "author": {"login": "app/agent-factory-swarm", "is_bot": True}},
            {"headRefName": "copilot/y", "author": {"login": "app/copilot-swe-agent", "is_bot": True}},
            {"headRefName": "z", "author": {"login": "martins-vds", "is_bot": False}}]) + "'\n")
        gh.chmod(0o755)
        self.assertEqual(self.mod.app_pr_branches(str(gh)), {"afs/x"})


class OrchestratorFollowupTest(SessionRecord):
    """WSL on #424: a workflow's push to an App PR branch isn't this session's; and a no-PR session's record counts."""

    def test_a_branch_moved_by_someone_else_is_not_this_sessions(self):
        before = self.mod.remote_heads(self.clone)
        other = self.clone.parent / "other"
        _git("clone", "-q", str(self.remote), str(other), cwd=self.clone.parent)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            _git("config", k, v, cwd=other)
        _git("checkout", "-q", "afs/x", cwd=other)
        (other / "w.txt").write_text("workflow")
        _git("add", "w.txt", cwd=other)
        _git("commit", "-qm", "workflow refresh", cwd=other)
        _git("push", "-q", "origin", "HEAD:refs/heads/afs/x", cwd=other)
        self.assertEqual(self.mod.updated_app_branches(self.clone, before, None, app_branches={"afs/x"}), [])

    def test_a_session_that_touched_no_pr_still_pushes_its_cost_record(self):
        self.assertIn("pushed afs/costs/sess-1", self.mod.push_cost_branches(self.clone))
        self.assertIn("afs/costs/sess-1", _git("branch", "--list", "afs/costs/*", cwd=self.remote))


class StackedRecordTest(SessionRecord):
    """WSL, adopt#28/#29: the record went to both stacked branches, so the child's base went stale."""

    def test_the_parent_of_a_stack_is_skipped(self):
        prs = [{"headRefName": "afs/acc", "baseRefName": "main"},
               {"headRefName": "afs/acc-final", "baseRefName": "afs/acc"},
               {"headRefName": "afs/other", "baseRefName": "main"}]
        self.assertEqual(self.mod.stacked_parents(None, prs=prs), {"afs/acc"})
        self.assertEqual(self.mod.stacked_parents(None), set())

    def test_only_the_top_branch_gets_the_record(self):
        self.opened.write_text("afs/x\n")
        _git("push", "-q", "origin", "HEAD:refs/heads/afs/x-final", cwd=self.clone)
        lines = self.mod.commit_session_records(self.clone, self.opened, 0, ["afs/x-final"], {"afs/x"})
        self.assertEqual(lines, ["committed .migration/costs/sess-1.json to afs/x-final"])


class ParkJournalTest(SessionRecord):
    """M7 (adopt ABW-301): a no-PR session's run journal collided with the ticket's own committed journal."""

    def test_a_no_pr_sessions_journal_is_moved_aside(self):
        j = self.clone / ".migration/evidence/runs/ABW-301.md"
        j.parent.mkdir(parents=True, exist_ok=True)
        j.write_text("| probe |\n")
        self.opened.write_text("")
        lines = self.mod.commit_session_records(self.clone, self.opened, 0)
        self.assertFalse(j.exists())
        parked = list((self.clone / ".migration/runs/ABW-301").glob("orchestrator-*.md"))
        self.assertEqual(len(parked), 1)
        self.assertEqual(parked[0].read_text(), "| probe |\n")
        self.assertTrue(any("moved its run journal .migration/evidence/runs/ABW-301.md" in ln for ln in lines))
        self.assertTrue(any(".migration/costs/sess-1.json" in ln for ln in lines), "the cost record is still named")


    def test_a_committed_journal_keeps_its_committed_copy(self):
        j = self.clone / ".migration/evidence/runs/ABR-301.md"
        j.parent.mkdir(parents=True, exist_ok=True)
        j.write_text("| committed |\n")
        _git("add", str(j), cwd=self.clone)
        _git("commit", "-qm", "journal on main", cwd=self.clone)
        j.write_text("| committed |\n| probe |\n")
        self.opened.write_text("")
        self.mod.commit_session_records(self.clone, self.opened, 0)
        self.assertEqual(j.read_text(), "| committed |\n")
        self.assertEqual(_git("status", "--porcelain", "--", str(j), cwd=self.clone), "")
        parked = list((self.clone / ".migration/runs/ABR-301").glob("orchestrator-*.md"))
        self.assertEqual(parked[0].read_text(), "| committed |\n| probe |\n")


class OrchestratorSessionRoleTest(SessionRecord):
    """The stop hook needs to know the session is the orchestrator's (adopt: checked as a Planner, then blocked)."""

    def test_the_session_env_names_the_orchestrator(self):
        env_file, path_file = self.clone / "env", self.clone / "path"
        env_file.write_text("A=1\n")
        path_file.write_text("")
        env = self.mod.session_env({"PATH": "/usr/bin"}, env_file, path_file)
        self.assertEqual(env["AFS_SESSION_ROLE"], "afs-program-orchestrator")
        self.assertEqual(env["A"], "1")


class PushAheadTest(SessionRecord):
    """M7 stand-in #278: a local Planner continuation committed and stopped without pushing; the orchestrator pushes
    a branch the session left ahead of its remote (fast-forward only) and reports one it can't."""
    def test_a_branch_left_ahead_is_pushed_and_a_diverged_one_is_reported(self):
        _git("checkout", "-q", "-b", "afs/x", "--track", "origin/afs/x", cwd=self.clone)
        (self.clone / "plan.md").write_text("plan")
        _git("add", "plan.md", cwd=self.clone)
        _git("commit", "-qm", "plan", cwd=self.clone)
        self.assertEqual(self.mod.push_ahead_branches(self.clone, 10 ** 10), [], "older than the session: left")
        lines = self.mod.push_ahead_branches(self.clone, 0)
        self.assertEqual(lines, ["pushed 1 unpushed commit(s) on `afs/x` the session left behind"])
        self.assertIn("plan.md", _git("ls-tree", "-r", "--name-only", "afs/x", cwd=self.remote))
        other = self.clone.parent / "other"
        _git("clone", "-q", "-b", "afs/x", str(self.remote), str(other), cwd=self.clone.parent)
        (other / "b.txt").write_text("b")
        _git("add", "b.txt", cwd=other)
        _git("-c", "user.name=o", "-c", "user.email=o@o", "commit", "-qm", "b", cwd=other)
        _git("push", "-q", "origin", "afs/x", cwd=other)
        (self.clone / "c.txt").write_text("c")
        _git("add", "c.txt", cwd=self.clone)
        _git("commit", "-qm", "c", cwd=self.clone)
        _git("fetch", "-q", "origin", cwd=self.clone)
        lines = self.mod.push_ahead_branches(self.clone, 0)
        self.assertTrue(any("1 ahead and 1 behind" in l for l in lines), lines)
        _git("checkout", "-q", "-b", "local-only", cwd=self.clone)
        lines = self.mod.push_ahead_branches(self.clone, 0)
        self.assertTrue(any("`local-only` has this session's commits and no remote branch" in l for l in lines), lines)

    def test_the_default_branch_is_never_pushed(self):
        # WSL on #496: a session commit on local main would have gone straight to main, past PR review
        main_before = _git("rev-parse", "main", cwd=self.remote).strip()
        (self.clone / "m.txt").write_text("m")
        _git("add", "m.txt", cwd=self.clone)
        _git("commit", "-qm", "on main", cwd=self.clone)
        lines = self.mod.push_ahead_branches(self.clone, 0)
        self.assertEqual(_git("rev-parse", "main", cwd=self.remote).strip(), main_before)
        self.assertTrue(any("(the default branch) has 1 commit(s)" in l for l in lines), lines)
