"""Return files: the generated schema, validate.py, and the CI check."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import check_return_contract as crc  # noqa: E402

RETURN = """role: afs-migrator
ticket: TC-02
issue: martins-vds/ai-factory-pilot-target#22
pr: martins-vds/ai-factory-pilot-target#38
gates: {build: 0, behavior: 0, idiom: 0, crap: 0, mutation_changed: 1.0, regression: 0}
evidence_logs: [.migration/evidence/runs/TC-02.md]
ledger_updated: [track-cargo.data-location]
quirk_tickets: []
new_tickets: []
handoff: null
"""


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


class ReturnFileTest(unittest.TestCase):
    def test_schema_is_generated_from_the_agents(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools/gen_return_schema.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)

    def validate(self, files, journals=None, gates=None, legacy=None):
        """files: returns/<name> → text; journals: ticket → rows (gate, command, result); gates: profile gates."""
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            (root / "returns").mkdir()
            for name, text in files.items():
                (root / "returns" / name).write_text(text)
            for ticket, rows in (journals or {}).items():
                (root / "evidence/runs").mkdir(parents=True, exist_ok=True)
                body = "".join(f"| 2026-11-02T00:00:0{i}+00:00 | {g} | 0 | 1.0 | `{c}` | `abc` |  | {r} |\n"
                               for i, (g, c, r) in enumerate(rows))
                (root / "evidence/runs" / f"{ticket}.md").write_text(
                    "# Run journal\n\n| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n"
                    "|---|---|---|---|---|---|---|---|\n" + body)
            if gates is not None:
                # Only the gates matter here; validate.py checks the profile against its schema too, so skip it.
                (root / "harness").mkdir(exist_ok=True)
                (root / "profile.yaml").write_text(json.dumps({"gates": gates}))
            if legacy is not None:
                (root / "harness").mkdir(exist_ok=True)
                (root / "harness/legacy-returns.json").write_text(json.dumps({"rule": "ADR-0017", "returns": legacy}))
            return subprocess.run([sys.executable, str(ROOT / "tools/validate.py"), t], capture_output=True, text=True)

    MUT = "python .migration/harness/tools/afs-mutation --changed-since origin/main"
    GATES = {"mutation_changed": [MUT]}

    def mutation_run(self, score="1.000", command=None):
        return {"TC-02": [("mutation", command or self.MUT, f"gate=mutation score={score} threshold=0.8")]}

    def errors(self, r):
        """validate.py's errors, ignoring the minimal test profile's own schema errors."""
        return [l for l in r.stderr.splitlines() if "profile.yaml" not in l and not l.startswith("AFS-TOOL ")]

    def test_validate_accepts_a_complete_return_file(self):
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN}, self.mutation_run(), self.GATES)
        self.assertEqual(self.errors(r), [])

    def test_finished_return_requires_a_meaningful_pr_reference(self):
        for text in (RETURN.replace("martins-vds/ai-factory-pilot-target#38", "null"),
                     RETURN.replace("pr: martins-vds/ai-factory-pilot-target#38\n", ""),
                     RETURN.replace("martins-vds/ai-factory-pilot-target#38", "work in progress")):
            with self.subTest(pr=text.split("pr:", 1)[1].splitlines()[0] if "pr:" in text else "missing"):
                r = self.validate({"TC-02.afs-migrator.yaml": text}, self.mutation_run(), self.GATES)
                self.assertIn("finished return requires a meaningful PR reference", r.stderr)
                self.assertIn("fill `pr:` before finishing", r.stderr)

    def test_roles_without_a_pr_contract_do_not_need_pr_attribution(self):
        orchestrator = (
            "role: afs-program-orchestrator\nticket: TC-02\nissue: martins-vds/ai-factory-pilot-target#22\n"
            "phase: 5\ndecisions: []\ndispatched: []\nawaiting_human: []\nnext_step: continue\n"
        )
        r = self.validate({"TC-02.afs-program-orchestrator.yaml": orchestrator})
        self.assertEqual(self.errors(r), [])

    def test_a_later_role_cannot_invalidate_a_committed_return(self):
        """Pilot HR-04C: the Verifier's failing runs appended to the shared journal must not break the
        Migrator's committed return; a return's score is checked as of its own last commit."""
        import tempfile as tf
        with tf.TemporaryDirectory() as d:
            root = pathlib.Path(d) / ".migration"
            (root / "returns").mkdir(parents=True)
            (root / "evidence/runs").mkdir(parents=True)
            (root / "profile.yaml").write_text(json.dumps({"gates": self.GATES}))
            head = ("# Run journal\n\n| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n"
                    "|---|---|---|---|---|---|---|---|\n")
            row = lambda i, code, res: f"| 2026-11-02T00:00:0{i}+00:00 | mutation | {code} | 1.0 | `{self.MUT}` | `x` |  | {res} |\n"
            journal = root / "evidence/runs/TC-02.md"
            journal.write_text(head + row(1, 0, "gate=mutation score=1.000 threshold=0.8"))
            ret = root / "returns/TC-02.afs-migrator.yaml"
            ret.write_text(RETURN)
            git = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True)
            git("init", "-q")
            git("add", "-A")
            git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "migrator")
            journal.write_text(journal.read_text() + row(2, 2, "gate=mutation score=n/a error=mutmut-failed"))
            git("add", "-A")
            git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "verifier runs")
            run = lambda: subprocess.run([sys.executable, str(ROOT / "tools/validate.py"), str(root)],
                                         capture_output=True, text=True)
            self.assertEqual(self.errors(run()), [], "checked against the journal as of the return's commit")
            ret.write_text(RETURN + "\n")                    # edited now: checked against the journal now
            self.assertIn("does not match the last mutation gate run of any session", run().stderr)

    def sessions(self, *per_session):
        """Journal rows for consecutive sessions, each starting with afs-setup-check's probe row."""
        rows = []
        for scores in per_session:
            rows.append(("setup-probe", "true", ""))
            rows += [("mutation", self.MUT, f"gate=mutation score={s} threshold=0.8") for s in scores]
        return {"TC-02": rows}

    def test_a_squash_merge_keeps_each_sessions_final_score(self):
        """Synthetic LL-03 (#88): the squash merge landed the migrator's return (0.800) and the re-verification
        session's rows (last 0.914) in one commit, and main's Migration state check went red."""
        text = RETURN.replace("mutation_changed: 1.0", "mutation_changed: 0.8")
        r = self.validate({"TC-02.afs-migrator.yaml": text}, self.sessions(["0.700", "0.800"], ["0.810", "0.914"]),
                          self.GATES)
        self.assertEqual(self.errors(r), [])

    def test_a_score_from_the_middle_of_a_session_still_fails(self):
        text = RETURN.replace("mutation_changed: 1.0", "mutation_changed: 0.7")
        r = self.validate({"TC-02.afs-migrator.yaml": text}, self.sessions(["0.700", "0.800"], ["0.914"]),
                          self.GATES)
        self.assertIn("does not match the last mutation gate run of any session", r.stderr)


    def test_scores_must_match_the_last_trusted_mutation_run(self):
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN}, self.mutation_run("0.912"), self.GATES)
        self.assertIn("does not match the last mutation gate run", r.stderr)
        self.assertIn("score=0.912", r.stderr)

    def test_result_lines_from_other_commands_are_ignored(self):
        fake = "echo AFS-RESULT gate=mutation score=1.000"
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN}, self.mutation_run(command=fake), self.GATES)
        self.assertIn("has no mutation gate run with a result", r.stderr)

    def test_gate_run_through_bash_c_counts(self):
        cmd = "bash -c '" + self.MUT + "'"
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN}, self.mutation_run(command=cmd), self.GATES)
        self.assertEqual(self.errors(r), [])

    def test_score_without_a_journal_fails(self):
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN}, gates=self.GATES)
        self.assertIn("has no mutation gate run with a result", r.stderr)

    def test_finished_return_needs_every_gate_or_a_reason(self):
        text = RETURN.replace("crap: 0", "crap: null")
        r = self.validate({"TC-02.afs-migrator.yaml": text}, self.mutation_run(), self.GATES)
        self.assertIn("gates.crap is null in a finished return", r.stderr)
        text = RETURN.replace("crap: 0", "'crap': 'n/a: no production code changed'")
        r = self.validate({"TC-02.afs-migrator.yaml": text}, self.mutation_run(), self.GATES)
        self.assertEqual(self.errors(r), [])
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN.replace("crap: 0", "crap: 'n/a'")},
                          self.mutation_run(), self.GATES)
        self.assertIn("gates/crap", r.stderr)

    def test_null_gates_are_fine_with_a_handoff(self):
        text = (RETURN.replace("mutation_changed: 1.0", "mutation_changed: null")
                .replace("pr: martins-vds/ai-factory-pilot-target#38", "pr: null")
                .replace("handoff: null", "handoff: .migration/handoffs/TC-02.md"))
        r = self.validate({"TC-02.afs-migrator.yaml": text})
        self.assertNotIn("in a finished return", r.stderr)
        self.assertNotIn("finished return requires a meaningful PR reference", r.stderr)

    def test_legacy_returns_are_exempt(self):
        historical = RETURN.replace("pr: martins-vds/ai-factory-pilot-target#38", "pr: null")
        r = self.validate({"TC-02.afs-migrator.yaml": historical}, legacy=["TC-02.afs-migrator.yaml"])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_committed_null_pr_history_is_grandfathered_until_the_return_changes(self):
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            migration = root / ".migration"
            ret = migration / "returns/TC-02.afs-migrator.yaml"
            ret.parent.mkdir(parents=True)
            ret.write_text(RETURN.replace("pr: martins-vds/ai-factory-pilot-target#38", "pr: null"))
            shutil.copy(ROOT / "templates/migration/profile.yaml", migration / "profile.yaml")
            (migration / "evidence/runs").mkdir(parents=True)
            (migration / "evidence/runs/TC-02.md").write_text(
                "# Run journal\n\n| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n"
                "|---|---|---|---|---|---|---|---|\n"
                "| 2026-11-02T00:00:00+00:00 | mutation | 0 | 1.0 | `" + self.MUT +
                "` | `abc` |  | gate=mutation score=1.000 threshold=0.8 |\n"
            )
            (migration / "harness").mkdir()
            (migration / "harness/legacy-returns.json").write_text(
                '{"rule":"ADR-0017","returns":[]}', encoding="utf-8")
            git(root, "init", "-q", "-b", "main")
            git(root, "add", "-A")
            git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "historical return")

            harness = migration / "harness"
            (harness / "tools").mkdir()
            shutil.copytree(ROOT / "schemas", harness / "schemas")
            for name in ("validate.py", "afs_trace.py", "check_plan.py"):
                shutil.copy(ROOT / "tools" / name, harness / "tools" / name)
            git(root, "add", "-A")
            git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "install PR rule")
            validate = lambda: subprocess.run(
                [sys.executable, str(harness / "tools/validate.py"), str(migration)],
                capture_output=True, text=True,
            )
            self.assertNotIn("finished return requires a meaningful PR reference", validate().stderr)

            ret.write_text(ret.read_text().replace("new_tickets: []", "new_tickets: [o/r#23]"))
            git(root, "add", "-A")
            git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "update return")
            self.assertIn("finished return requires a meaningful PR reference", validate().stderr)

    def test_validate_rejects_missing_keys_bad_gates_and_wrong_names(self):
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN.replace("handoff: null\n", "")})
        self.assertIn("'handoff' is a required property", r.stderr)
        r = self.validate({"TC-02.afs-migrator.yaml": RETURN.replace("build: 0", "build: [0]")})
        self.assertIn("gates/build", r.stderr)
        r = self.validate({"tc2.yaml": RETURN})
        self.assertIn("file name must be 'TC-02.afs-migrator.yaml'", r.stderr)

    def test_validate_enforces_contract_values(self):
        verifier = ("role: afs-verifier\nticket: TC-14\nissue: o/r#34\npr: o/r#61\nverdict: passed\n"
                    "gates: {build: 0, behavior: 0, idiom: 0, crap: 14, mutation_changed: n/a, regression: 0}\n"
                    "evidence_logs: []\nfindings: [{severity: resolved, where: x, what: y}]\n"
                    "tests_added: []\nledger_issues: []\nquirk_tickets: []\n")
        r = self.validate({"TC-14.afs-verifier.yaml": verifier})
        self.assertIn("verdict", r.stderr)
        self.assertIn("gates/mutation_changed", r.stderr)
        self.assertIn("findings/0/severity", r.stderr)
        fixed = (verifier.replace("verdict: passed", "verdict: pass")
                 .replace("mutation_changed: n/a", "'mutation_changed': 'n/a: covered by the builder run'")
                 .replace("severity: resolved", "severity: minor"))
        r = self.validate({"TC-14.afs-verifier.yaml": fixed})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_ci_check_wants_a_changed_return_file_for_the_closed_issue(self):
        with tempfile.TemporaryDirectory() as t:
            repo = pathlib.Path(t)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
            git(repo, "checkout", "-q", "-b", "copilot/tc-02")
            self.assertEqual(crc.changed_return_files("main", repo), [])
            self.assertFalse(crc.check("Fixes #22", [], repo)[0])
            (repo / ".migration/returns").mkdir(parents=True)
            (repo / ".migration/returns/TC-02.afs-migrator.yaml").write_text(RETURN)
            git(repo, "add", "-A")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "work")
            files = crc.changed_return_files("main", repo)
            self.assertEqual(files, [".migration/returns/TC-02.afs-migrator.yaml"])
            self.assertTrue(crc.check("Fixes #22", files, repo)[0])
            ok, msg = crc.check("Fixes #23", files, repo)
            self.assertFalse(ok)
            self.assertIn("#23", msg)
            # A fix or Verifier on its own issue (#147, a sub-issue of ticket #22) names the ticket.
            parent = {"147": "22"}.get
            self.assertTrue(crc.check("Fixes #147", files, repo, parent_of=parent)[0], "the parent ticket counts")
            self.assertFalse(crc.check("Fixes #148", files, repo, parent_of=parent)[0], "no parent: no match")

    def test_pasted_contract_is_detected(self):
        self.assertTrue(crc.pasted_contract("Done.\n\n```yaml\n" + RETURN + "```\n"))
        self.assertFalse(crc.pasted_contract("Return file: `.migration/returns/TC-02.afs-migrator.yaml`"))
        self.assertFalse(crc.pasted_contract("```yaml\nfoo: 1\n```"))

    def test_only_agent_prs_are_checked(self):
        self.assertFalse(crc.is_agent_pr({"head": {"ref": "harness/x"}, "user": {"login": "martins-vds"}}))
        self.assertTrue(crc.is_agent_pr({"head": {"ref": "copilot/tc-03"}, "user": {"login": "Copilot"}}))
        # ADR-0080: a local worker's session PR is opened under the operator's account, on local/<ticket>
        self.assertTrue(crc.is_agent_pr({"head": {"ref": "local/HM-07"}, "user": {"login": "martins-vds"}}))
        # M7: the recordings workflow's PR (a bot author) failed for having no return file; no session made it
        for ref, who in (("afs/recordings-51385288251", "github-actions[bot]"),
                         ("afs/graph-source-full-42", "afs-factory[bot]")):
            self.assertFalse(crc.is_agent_pr({"head": {"ref": ref}, "user": {"login": who}}))
        # an agent's own afs/ branch is still an agent PR
        self.assertTrue(crc.is_agent_pr({"head": {"ref": "afs/bookcatalog-read-plan-15b"},
                                         "user": {"login": "afs-factory[bot]"}}))


class SupersededReturnTest(unittest.TestCase):
    PATH = ".migration/returns/TC-02.afs-migrator.yaml"
    PR = "https://github.com/martins-vds/ai-factory-pilot-target/pull/38"
    LATEST = RETURN.replace("#22", "#23").replace("#38", "#39")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = pathlib.Path(temp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "commit", "-q", "--allow-empty", "-m", "base")
        git(self.repo, "checkout", "-q", "-b", "copilot/work")

    def commit(self, text, session_record=True, finish_check=True):
        path = self.repo / self.PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if session_record:                                    # each session commits its record as its last step
            self.sessions = getattr(self, "sessions", 0) + 1
            record = self.repo / f".migration/costs/session-{self.sessions}.json"
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text("{}", encoding="utf-8")
            if finish_check:
                check = self.repo / f".migration/evidence/finish-check/session-{self.sessions}.json"
                check.parent.mkdir(parents=True, exist_ok=True)
                check.write_text("[]", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "return")

    def check(self, body="Fixes #22", **kwargs):
        return crc.check(body, crc.changed_return_files("main", self.repo), self.repo,
                         base="main", pr_url=self.PR, **kwargs)

    def revision(self, ref):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", ref], text=True).strip()

    def actions_event_result(self, head, base):
        event = self.repo / "event.json"
        event.write_text(json.dumps({"pull_request": {
            "head": {"ref": "copilot/work", "sha": head},
            "base": {"ref": "main", "sha": base},
            "body": "Fixes #22", "html_url": self.PR,
        }}), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(ROOT / "tools/check_return_contract.py"),
             "--base", "main", "--event", str(event)], cwd=self.repo,
            env={**os.environ, "GITHUB_REPOSITORY": ""},
            capture_output=True, text=True,
        )

    def test_superseded_return_preserves_this_prs_attribution(self):
        self.commit(RETURN)
        self.commit(self.LATEST)
        ok, message = self.check()
        self.assertTrue(ok, message)
        self.assertIn("superseded attribution", message)
        self.assertIn(self.PATH + "@", message)
        self.assertIn("not a passing verdict", message)
        self.assertEqual((self.repo / self.PATH).read_text(), self.LATEST)
        self.assertTrue(self.check("Fixes #147", parent_of={"147": "22"}.get)[0])

    def test_cli_passes_event_identity_and_base_to_history_check(self):
        self.commit(RETURN)
        self.commit(self.LATEST)
        event = self.repo / "event.json"
        event.write_text(json.dumps({"pull_request": {
            "head": {"ref": "copilot/work", "sha": self.revision("HEAD")},
            "base": {"ref": "main", "sha": self.revision("main")},
            "body": "Fixes #22", "html_url": self.PR,
        }}), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/check_return_contract.py"),
             "--base", "main", "--event", str(event)], cwd=self.repo,
            env={**os.environ, "GITHUB_REPOSITORY": ""}, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("superseded attribution", result.stdout)
        self.assertIn("AFS-TOOL check_return_contract.py exit=0", result.stderr)

    def advance_main(self):
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "later on main")
        git(self.repo, "checkout", "-q", "copilot/work")

    def test_cli_accepts_a_base_that_moved_on_since_the_event(self):
        """Pilot #243, #229, #260: a merge to main after the PR's last event must not fail every open PR."""
        self.commit(RETURN)
        self.commit(self.LATEST)
        stale = self.revision("main")
        self.advance_main()
        result = self.actions_event_result(self.revision("HEAD"), stale)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("base moved on since the PR's last event", result.stdout)

    def test_cli_still_rejects_a_base_the_event_commit_is_not_part_of(self):
        self.commit(RETURN)
        unrelated = self.revision("HEAD")             # the PR's own head is not part of main's history
        result = self.actions_event_result(self.revision("HEAD"), unrelated)
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not resolve to event base.sha", result.stdout)

    def stacked_event(self, base_ref):
        event = self.repo / "event.json"
        event.write_text(json.dumps({"repository": {"default_branch": "main"}, "pull_request": {
            "head": {"ref": "copilot/fix", "sha": self.revision("HEAD")},
            "base": {"ref": base_ref, "sha": self.revision(base_ref)},
            "body": "Fixes #320", "html_url": "https://github.com/martins-vds/ai-factory-pilot-target/pull/321",
        }}), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(ROOT / "tools/check_return_contract.py"), "--base", base_ref, "--event", str(event)],
            cwd=self.repo, env={**os.environ, "GITHUB_REPOSITORY": ""}, capture_output=True, text=True)

    def test_stacked_pr_needs_a_return_but_not_its_own_identity(self):
        """Pilot BK-05A: a fix session on another PR's branch can't name a PR that doesn't exist yet."""
        self.commit(RETURN)                                   # the work PR's return, naming #38
        git(self.repo, "branch", "copilot/verify")
        git(self.repo, "checkout", "-q", "-b", "copilot/fix")
        self.commit(self.LATEST)                              # the fix session's edit names #39, not #321
        result = self.stacked_event("copilot/verify")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("checked on the PR into main", result.stdout)

    def test_a_handoff_without_a_return_is_named_as_a_handoff(self):
        # M7 adopt#103: a blocked session's PR read as "no return file", not as the handoff it was
        path = self.repo / ".migration/handoffs/FLK-094.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("## Handoff\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "handoff")
        ok, msg = crc.check("x", [], self.repo, base="main")
        self.assertFalse(ok)
        self.assertIn("hands off (.migration/handoffs/FLK-094.md) without a return file", msg)
        ok, msg = crc.check("x", [], self.repo)
        self.assertIn("no return file in this PR", msg, "without a base, the plain message")

    def test_an_agent_pr_without_a_session_record_fails(self):
        self.commit(RETURN, session_record=False)
        result = self.actions_event_result(self.revision("HEAD"), self.revision("main"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Session record missing", result.stdout)
        self.assertIn("return file(s)", result.stdout, "the return is still checked and reported")
        self.assertEqual(crc.added_session_records("main", str(self.repo)), [])
        self.commit(RETURN.replace("#22", "#22 "), session_record=True)
        self.assertEqual(crc.added_session_records("main", str(self.repo)), [".migration/costs/session-1.json"])

    def test_an_agent_pr_with_a_cost_record_but_no_finish_check_fails(self):
        # M7 adopt#83: the worker committed only the cost record; the hooks' finish-check proof was lost
        self.commit(RETURN, finish_check=False)
        result = self.actions_event_result(self.revision("HEAD"), self.revision("main"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("no finish-check record", result.stdout)
        self.assertEqual(crc.added_finish_checks("main", str(self.repo)), [])
        self.assertIsNone(crc.session_record_problem(["c.json"]), "None skips the finish-check rule")
        manual = self.repo / ".migration/evidence/finish-check/manual-BCR-101-afs-migrator.json"
        manual.parent.mkdir(parents=True, exist_ok=True)
        manual.write_text("[]")
        _git = __import__("subprocess").run
        _git(["git", "add", "-A"], cwd=self.repo, check=True)
        _git(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "by hand"], cwd=self.repo, check=True)
        self.assertEqual(crc.added_finish_checks("main", str(self.repo)), [], "a by-hand trace isn't the hook's")

    def test_a_changed_or_billing_file_is_not_a_new_session_record(self):
        for name in ("billing/2026-12-18.json", "report.md"):
            path = self.repo / ".migration/costs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
        self.commit(RETURN, session_record=False)
        self.assertEqual(crc.added_session_records("main", str(self.repo)), [])

    def test_stacked_pr_without_a_return_still_fails(self):
        self.commit(RETURN)
        git(self.repo, "branch", "copilot/verify")
        git(self.repo, "checkout", "-q", "-b", "copilot/fix")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "no return")
        result = self.stacked_event("copilot/verify")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no return file in this PR", result.stdout)

    def test_cli_fails_explicitly_when_event_shas_are_missing(self):
        self.commit(RETURN)
        event = self.repo / "event.json"
        event.write_text(json.dumps({"pull_request": {
            "head": {"ref": "copilot/work"}, "base": {"ref": "main"},
            "body": "Fixes #22", "html_url": self.PR,
        }}), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/check_return_contract.py"),
             "--base", "main", "--event", str(event)], cwd=self.repo,
            env={**os.environ, "GITHUB_REPOSITORY": ""},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("must include head.sha and base.sha", result.stdout)

    def test_event_pr_must_match_the_completed_return_it_owns(self):
        self.commit(RETURN.replace("#38", "#40"))
        ok, message = self.check()
        self.assertFalse(ok)
        self.assertIn("must identify this PR", message)

    def test_a_characterizer_return_that_names_a_pr_must_name_this_one(self):
        """M7 #186: a Characterizer continuation's return named the PR below it (#182); the role's schema doesn't
        require `pr`, so it wasn't checked."""
        char = ("role: afs-characterizer\nticket: TC-02\nissue: martins-vds/ai-factory-pilot-target#22\n"
                "pr: martins-vds/ai-factory-pilot-target#40\ntier_used: {A: 0, B: 0, C: 0}\n"
                "suite: {cases: 1, passing: 1}\npredicted_vs_observed: {match: 0, differs: 0}\n"
                "ledger_updated: []\nquirk_tickets: []\nreview_only_requests: []\nhandoff: null\n")
        self.PATH = ".migration/returns/TC-02.afs-characterizer.yaml"
        self.commit(char)
        ok, message = self.check()
        self.assertFalse(ok)
        self.assertIn("must identify this PR", message)
        self.commit(char.replace("#40", "#38"))                    # this PR: fine
        self.assertTrue(self.check()[0], self.check()[1])

    def test_one_correct_return_does_not_attest_another_new_wrong_pr_return(self):
        self.commit(RETURN)
        other = self.repo / ".migration/returns/TC-03.afs-migrator.yaml"
        other.write_text(RETURN.replace("TC-02", "TC-03").replace("#38", "#40"), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "commit", "-qm", "add another return directly on this PR")
        ok, message = self.check()
        self.assertFalse(ok, message)
        self.assertIn("TC-03.afs-migrator.yaml", message)

    def test_superseded_proof_does_not_excuse_an_unrelated_new_wrong_pr_return(self):
        self.commit(RETURN)
        self.commit(self.LATEST)
        other = self.repo / ".migration/returns/TC-03.afs-migrator.yaml"
        other.write_text(RETURN.replace("TC-02", "TC-03").replace("#22", "#24").replace("#38", "#40"),
                         encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "commit", "-qm", "add unrelated return after superseding the first")
        ok, message = self.check()
        self.assertFalse(ok, message)
        self.assertIn("TC-03.afs-migrator.yaml", message)

    def test_stacked_pr_does_not_revalidate_inherited_return_identity(self):
        self.commit(RETURN)
        git(self.repo, "branch", "work-base")
        git(self.repo, "checkout", "-q", "-b", "copilot/verifier")
        verifier_path = ".migration/returns/TC-02.afs-verifier.yaml"
        verifier = (
            "role: afs-verifier\nticket: TC-02\nissue: martins-vds/ai-factory-pilot-target#34\n"
            "pr: martins-vds/ai-factory-pilot-target#61\nverdict: pass\n"
            "gates: {build: 0, behavior: 0, idiom: 0, crap: 0, mutation_changed: 1.0, regression: 0}\n"
            "evidence_logs: []\nfindings: []\ntests_added: []\nledger_issues: []\nquirk_tickets: []\n"
        )
        path = self.repo / verifier_path
        path.write_text(verifier, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "verifier return")
        files = crc.changed_return_files("work-base", self.repo)
        self.assertEqual(files, [verifier_path])
        ok, message = crc.check(
            "Fixes #34", files, self.repo, base="work-base",
            pr_url="https://github.com/martins-vds/ai-factory-pilot-target/pull/61",
        )
        self.assertTrue(ok, message)

    def test_default_branch_pr_preserves_a_merged_childs_original_pr(self):
        git(self.repo, "checkout", "-q", "-b", "completed-child")
        self.commit(RETURN.replace("#38", "#61"))
        git(self.repo, "checkout", "-q", "copilot/work")
        own = self.repo / ".migration/returns/TC-02.afs-program-orchestrator.yaml"
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text(
            "role: afs-program-orchestrator\nticket: TC-02\n"
            "issue: martins-vds/ai-factory-pilot-target#22\nphase: 5\n"
            "decisions: []\ndispatched: []\nawaiting_human: []\nnext_step: continue\n",
            encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "commit", "-qm", "coordinator owns only its own return")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "merge", "--no-ff", "-qm", "integrate completed child", "completed-child")
        ok, message = self.check()
        self.assertTrue(ok, message)

    def test_parent_edit_after_child_merge_is_not_mistaken_for_inheritance(self):
        git(self.repo, "checkout", "-q", "-b", "completed-child")
        self.commit(RETURN.replace("#38", "#61"))
        git(self.repo, "checkout", "-q", "copilot/work")
        own = self.repo / ".migration/returns/TC-02.afs-program-orchestrator.yaml"
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text(
            "role: afs-program-orchestrator\nticket: TC-02\n"
            "issue: martins-vds/ai-factory-pilot-target#22\nphase: 5\n"
            "decisions: []\ndispatched: []\nawaiting_human: []\nnext_step: continue\n",
            encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "commit", "-qm", "coordinator owns only its own return")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "merge", "--no-ff", "-qm", "integrate completed child", "completed-child")
        inherited = self.repo / self.PATH
        inherited.write_text(inherited.read_text().replace("#61", "#62"), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "commit", "-qm", "change the child return on the parent PR")
        ok, message = self.check()
        self.assertFalse(ok, message)
        self.assertIn("TC-02.afs-migrator.yaml", message)

    def test_actions_synthetic_merge_uses_event_head_for_owned_return_identity(self):
        self.commit(RETURN.replace("#38", "#40"))
        head = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        base = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "main"], text=True).strip()
        git(self.repo, "checkout", "-q", "-b", "actions-test-merge", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "merge", "--no-ff", "-qm", "GitHub Actions test merge", "copilot/work")
        result = self.actions_event_result(head, base)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("must identify this PR", result.stdout)

    def test_actions_synthetic_merge_accepts_correct_event_owned_return(self):
        self.commit(RETURN)
        head = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        base = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "main"], text=True).strip()
        git(self.repo, "checkout", "-q", "-b", "actions-test-merge", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "merge", "--no-ff", "-qm", "GitHub Actions test merge", "copilot/work")
        result = self.actions_event_result(head, base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_actions_synthetic_merge_preserves_a_child_return_inherited_by_event_head(self):
        base = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "main"], text=True).strip()
        git(self.repo, "checkout", "-q", "-b", "completed-child")
        self.commit(RETURN.replace("#38", "#61"))
        git(self.repo, "checkout", "-q", "copilot/work")
        own = self.repo / ".migration/returns/TC-02.afs-program-orchestrator.yaml"
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text(
            "role: afs-program-orchestrator\nticket: TC-02\n"
            "issue: martins-vds/ai-factory-pilot-target#22\nphase: 5\n"
            "decisions: []\ndispatched: []\nawaiting_human: []\nnext_step: continue\n",
            encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "commit", "-qm", "coordinator owns only its own return")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "merge", "--no-ff", "-qm", "integrate completed child", "completed-child")
        head = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        git(self.repo, "checkout", "-q", "-b", "actions-test-merge", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
            "merge", "--no-ff", "-qm", "GitHub Actions test merge", "copilot/work")
        result = self.actions_event_result(head, base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wrong_pr_cannot_borrow_history(self):
        self.commit(RETURN.replace("#38", "#40"))
        self.commit(self.LATEST)
        self.assertFalse(self.check()[0])

    def test_wrong_repository_cannot_borrow_an_issue_number(self):
        self.commit(RETURN.replace("issue: martins-vds/ai-factory-pilot-target",
                                   "issue: other/repository"))
        self.commit(self.LATEST)
        self.assertFalse(self.check()[0])

    def test_wrong_ticket_or_role_cannot_borrow_history(self):
        for old in (RETURN.replace("ticket: TC-02", "ticket: TC-03"),
                    RETURN.replace("role: afs-migrator", "role: afs-verifier")):
            with self.subTest(old=old):
                self.commit(old)
                self.commit(self.LATEST)
                ok, message = self.check()
                self.assertFalse(ok)
                self.assertIn("ticket/role differs", message)

    def test_invalid_historical_schema_cannot_prove_attribution(self):
        self.commit(RETURN.replace("handoff: null\n", ""))
        self.commit(self.LATEST)
        ok, message = self.check()
        self.assertFalse(ok)
        self.assertIn("historical return is not schema-valid", message)

    def test_invalid_current_return_cannot_borrow_valid_history(self):
        self.commit(RETURN)
        self.commit(self.LATEST.replace("handoff: null\n", ""))
        ok, message = self.check()
        self.assertFalse(ok)
        self.assertIn("current return is not schema-valid", message)

    def test_malformed_historical_yaml_does_not_replace_valid_proof(self):
        self.commit(RETURN)
        self.commit("issue: [\n")
        self.commit(self.LATEST)
        self.assertTrue(self.check()[0])

    def test_base_only_return_cannot_prove_attribution(self):
        git(self.repo, "checkout", "-q", "main")
        self.commit(RETURN)
        git(self.repo, "checkout", "-q", "copilot/work")
        git(self.repo, "merge", "--ff-only", "main")
        self.commit(self.LATEST)
        self.assertFalse(self.check()[0])

    def test_unrelated_branch_cannot_prove_attribution(self):
        git(self.repo, "checkout", "-q", "-b", "unrelated", "main")
        self.commit(RETURN)
        git(self.repo, "checkout", "-q", "copilot/work")
        self.commit(self.LATEST)
        self.assertFalse(self.check()[0])

    def test_deleted_return_cannot_prove_attribution(self):
        self.commit(RETURN)
        (self.repo / self.PATH).unlink()
        path = self.repo / ".migration/returns/TC-03.afs-migrator.yaml"
        path.write_text(self.LATEST.replace("TC-02", "TC-03"), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "replace")
        self.assertFalse(self.check()[0])


class ShallowHistorySetupTest(unittest.TestCase):
    def ancestry_preflight(self):
        skill = (ROOT / "skills/afs-setup-check/SKILL.md").read_text(encoding="utf-8")
        match = re.search(
            r"(?ms)^# BEGIN AFS target ancestry preflight\n(.*?)^# END AFS target ancestry preflight$",
            skill,
        )
        self.assertIsNotNone(match, "setup skill must bracket the executable ancestry preflight")
        return skill, match.group(1)

    def run_preflight(self, repo, script):
        return subprocess.run(
            ["bash", "-c", script + '\nprintf "VALIDATION_SENTINEL_REACHED\\n"\n'],
            cwd=repo, capture_output=True, text=True,
        )

    def test_setup_ancestry_preflight_is_executable_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            origin = root / "origin"
            origin.mkdir()
            git(origin, "init", "-q", "-b", "main")
            (origin / "history.txt").write_text("first\n", encoding="utf-8")
            git(origin, "add", "history.txt")
            git(origin, "-c", "user.name=test", "-c", "user.email=test@example.com",
                "commit", "-qm", "first")
            (origin / "history.txt").write_text("first\nsecond\n", encoding="utf-8")
            git(origin, "add", "history.txt")
            git(origin, "-c", "user.name=test", "-c", "user.email=test@example.com",
                "commit", "-qm", "second")
            skill, preflight = self.ancestry_preflight()
            self.assertIn('input "is not present" without check 4', skill)

            shallow = root / "shallow"
            git(root, "clone", "-q", "--depth", "1", origin.as_uri(), str(shallow))
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(shallow), "rev-parse", "--is-shallow-repository"], text=True).strip(),
                "true")
            prepared = self.run_preflight(shallow, preflight)
            self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
            self.assertIn("VALIDATION_SENTINEL_REACHED", prepared.stdout)
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(shallow), "rev-parse", "--is-shallow-repository"], text=True).strip(),
                "false")

            complete = root / "complete"
            git(root, "clone", "-q", origin.as_uri(), str(complete))
            git(complete, "remote", "remove", "origin")
            no_op = self.run_preflight(complete, preflight)
            self.assertEqual(no_op.returncode, 0, no_op.stdout + no_op.stderr)
            self.assertIn("VALIDATION_SENTINEL_REACHED", no_op.stdout)

            missing_origin = root / "missing-origin"
            git(root, "clone", "-q", "--depth", "1", origin.as_uri(), str(missing_origin))
            git(missing_origin, "remote", "remove", "origin")
            unavailable = self.run_preflight(missing_origin, preflight)
            self.assertNotEqual(unavailable.returncode, 0)
            self.assertNotIn("VALIDATION_SENTINEL_REACHED", unavailable.stdout)
            self.assertIn("setup is blocked", unavailable.stdout)

            shallow_origin = root / "shallow-origin.git"
            git(root, "clone", "-q", "--bare", "--depth", "1", origin.as_uri(), str(shallow_origin))
            remains_shallow = root / "remains-shallow"
            git(root, "clone", "-q", "--depth", "1", shallow_origin.as_uri(), str(remains_shallow))
            still_shallow = self.run_preflight(remains_shallow, preflight)
            self.assertNotEqual(still_shallow.returncode, 0)
            self.assertNotIn("VALIDATION_SENTINEL_REACHED", still_shallow.stdout)
            self.assertIn("remains shallow", still_shallow.stdout)
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(remains_shallow), "rev-parse", "--is-shallow-repository"],
                    text=True).strip(),
                "true")

            not_git = root / "not-git"
            not_git.mkdir()
            outside_git = self.run_preflight(not_git, preflight)
            self.assertNotEqual(outside_git.returncode, 0)
            self.assertNotIn("VALIDATION_SENTINEL_REACHED", outside_git.stdout)
            self.assertIn("cannot inspect target Git history", outside_git.stdout)

    def test_inherited_null_pr_return_passes_after_required_history_is_prepared(self):
        return_text = """role: afs-verifier
ticket: T-1
issue: example/target#1
pr: null
verdict: blocked
gates:
  build: "n/a: setup did not run"
  behavior: "n/a: setup did not run"
  idiom: "n/a: setup did not run"
  crap: "n/a: setup did not run"
  mutation_changed: "n/a: setup did not run"
  regression: "n/a: setup did not run"
evidence_logs: []
findings: []
tests_added: []
ledger_issues: []
quirk_tickets: []
"""
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            origin, clone = root / "origin", root / "clone"
            origin.mkdir()
            git(origin, "init", "-q", "-b", "main")
            tools = origin / ".migration/harness/tools"
            returns = origin / ".migration/returns"
            tools.mkdir(parents=True)
            returns.mkdir(parents=True)
            validate = (ROOT / "tools/validate.py").read_text(encoding="utf-8")
            (tools / "validate.py").write_text(
                validate.replace('PR_ATTRIBUTION_RULE_V1 = "PR_ATTRIBUTION_RULE_V1"',
                                 'PR_ATTRIBUTION_RULE_V1 = "OLD_RULE_MARKER"')
                .replace('VERIFIER_VERDICT_RULE_V1 = "VERIFIER_VERDICT_RULE_V1"',
                         'VERIFIER_VERDICT_RULE_V1 = "OLD_VERIFIER_MARKER"')
                .replace('VERIFIER_RULES_RULE_V1 = "VERIFIER_RULES_RULE_V1"',
                         'VERIFIER_RULES_RULE_V1 = "OLD_RULES_MARKER"')
                .replace('LEDGER_RULES_RULE_V1 = "LEDGER_RULES_RULE_V1"',
                         'LEDGER_RULES_RULE_V1 = "OLD_LEDGER_RULES_MARKER"'),
                encoding="utf-8")
            shutil.copyfile(ROOT / "tools/afs_trace.py", tools / "afs_trace.py")
            shutil.copyfile(ROOT / "tools/check_plan.py", tools / "check_plan.py")
            return_path = returns / "T-1.afs-verifier.yaml"
            return_path.write_text(return_text, encoding="utf-8")
            git(origin, "add", "-A")
            git(origin, "-c", "user.name=test", "-c", "user.email=test@example.com",
                "commit", "-qm", "historical return")
            (tools / "validate.py").write_text(validate, encoding="utf-8")
            git(origin, "add", str(tools / "validate.py"))
            git(origin, "-c", "user.name=test", "-c", "user.email=test@example.com",
                "commit", "-qm", "introduce PR attribution rule")
            git(clone.parent, "clone", "-q", "--depth", "1", origin.as_uri(), str(clone))

            def validate_state():
                return subprocess.run(
                    [sys.executable, str(clone / ".migration/harness/tools/validate.py"),
                     str(clone / ".migration"), "--schemas", str(ROOT / "schemas")],
                    capture_output=True, text=True)

            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(clone), "rev-parse", "--is-shallow-repository"], text=True).strip(),
                "true")
            before_fetch = validate_state()
            self.assertEqual(before_fetch.returncode, 1)
            self.assertIn("the clone's history is shallow", before_fetch.stderr)

            setup_skill, preflight = self.ancestry_preflight()
            self.assertIn("write a blocking handoff", setup_skill)
            prepared = self.run_preflight(clone, preflight)
            self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
            self.assertIn("VALIDATION_SENTINEL_REACHED", prepared.stdout)
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(clone), "rev-parse", "--is-shallow-repository"], text=True).strip(),
                "false")
            after_fetch = validate_state()
            self.assertEqual(after_fetch.returncode, 0, after_fetch.stderr)

            inherited = clone / ".migration/returns/T-1.afs-verifier.yaml"
            inherited.write_text(inherited.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
            edited = validate_state()
            self.assertEqual(edited.returncode, 1)
            self.assertIn("finished return requires a meaningful PR reference", edited.stderr)
            git(clone, "checkout", "--", ".migration/returns/T-1.afs-verifier.yaml")

            new_return = clone / ".migration/returns/T-2.afs-verifier.yaml"
            new_return.write_text(return_text.replace("T-1", "T-2"), encoding="utf-8")
            added = validate_state()
            self.assertEqual(added.returncode, 1)
            self.assertIn("finished return requires a meaningful PR reference", added.stderr)


if __name__ == "__main__":
    unittest.main()


class StackedReturnTest(unittest.TestCase):
    """ADR-0040: a Verifier's PR merges into the migrator's branch, so the migrator's PR carries a return naming
    the Verifier's PR. Synthetic LL-05 (#120) failed "Agent PR commits its return file" after the stack refresh
    put the Verifier's branch on the first-parent line, where `inherited_from_merge` no longer saw it."""
    VERIFIER = ("role: afs-verifier\nticket: LL-05\nissue: o/r#121\npr: o/r#123\nverdict: pass\ngates: null\n"
                "evidence_logs: []\nfindings: []\ntests_added: []\nledger_issues: []\nquirk_tickets: []\n")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        (self.root / "README").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.path = ".migration/returns/LL-05.afs-verifier.yaml"
        (self.root / ".migration/returns").mkdir(parents=True)
        (self.root / self.path).write_text(self.VERIFIER)
        self.git("add", "-A")
        self.git("commit", "-qm", "verifier return")
        self.verifier_head = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def stacked(self, pull, head="HEAD"):
        doc_pr = crc.pr_identity("o/r#123")
        expected = crc.pr_identity("https://github.com/o/r/pull/120")
        return crc.stacked_into(doc_pr, expected, "copilot/ll-05", lambda n: pull if n == 123 else None,
                                self.root, head, self.path)

    def pull(self, **over):
        p = {"merged_at": "2026-11-14T20:00:00Z", "base": {"ref": "copilot/ll-05"}, "head": {"sha": self.verifier_head}}
        p.update(over)
        return p

    def test_a_merged_verifier_pr_into_this_branch_counts(self):
        self.assertTrue(self.stacked(self.pull()))

    def test_an_unmerged_or_elsewhere_based_pr_does_not(self):
        self.assertFalse(self.stacked(self.pull(merged_at=None)))
        self.assertFalse(self.stacked(self.pull(base={"ref": "main"})))

    def test_a_return_changed_after_the_verifier_merged_does_not(self):
        (self.root / self.path).write_text("role: afs-verifier\nverdict: pass\n")
        self.git("commit", "-qam", "migrator edits the verifier's return")
        self.assertFalse(self.stacked(self.pull()))


class SpecOwnerTest(unittest.TestCase):
    """ADR-0062: in an agent PR, only a Characterizer's return goes with a change to `.migration/spec/`."""

    def test_a_migrator_pr_that_changes_the_spec_fails_and_a_characterizer_pr_passes(self):
        spec = [".migration/spec/fees/late.yaml"]
        msg = crc.spec_owner_problem(spec, [".migration/returns/FE-01.afs-migrator.yaml"])
        self.assertIn("changes the customer spec (.migration/spec/fees/late.yaml) but isn't a Characterizer's", msg)
        self.assertIn("FE-01.afs-migrator.yaml", msg)
        self.assertIn("none", crc.spec_owner_problem(spec, []))
        self.assertIsNone(crc.spec_owner_problem(spec, [".migration/returns/FE-00.afs-characterizer.yaml"]))
        self.assertIsNone(crc.spec_owner_problem([], [".migration/returns/FE-01.afs-migrator.yaml"]))


class AdoptedToMigratedTest(unittest.TestCase):
    """ADR-0112, M7 adopt#25: a `mode: adopt` Migrator set adopted capabilities `migrated` before acceptance."""

    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)
        for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@e.x"]):
            subprocess.run(["git", *args], cwd=self.d, check=True)
        self.write(".migration/ledger/book.read.yaml", "id: book.read\nstatus: adopted\n")
        self.write(".migration/ledger/book.create.yaml", "id: book.create\nstatus: adopted\n")
        self.write(".migration/plan/reads.tickets.yaml", "tickets:\n  - id: ABR-304\n    capabilities: [book.read]\n"
                   "  - id: ABW-404\n    capabilities: [book.create]\n")
        self.base = self.commit("base")

    def write(self, path, text):
        p = self.d / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, msg):
        subprocess.run(["git", "add", "-A"], cwd=self.d, check=True)
        subprocess.run(["git", "commit", "-qm", msg], cwd=self.d, check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.d, capture_output=True, text=True).stdout.strip()

    def problem(self):
        return crc.adopted_to_migrated_problem(self.base, root=str(self.d), head="HEAD")

    def test_migrated_without_acceptance_fails(self):
        self.write(".migration/ledger/book.read.yaml", "id: book.read\nstatus: migrated\n")
        self.commit("migrator")
        msg = self.problem()
        self.assertIn(".migration/ledger/book.read.yaml went from `adopted` to `migrated`", msg)
        self.assertNotIn("book.create", msg)

    def test_a_failed_acceptance_record_is_not_enough(self):
        self.write(".migration/ledger/book.read.yaml", "id: book.read\nstatus: migrated\n")
        self.write(".migration/evidence/acceptance-runs/1-1.json", json.dumps({"status": "failed", "ticket": "ABR-304"}))
        self.commit("acceptance failed")
        self.assertIsNotNone(self.problem())

    def test_a_passed_acceptance_record_in_the_pr_allows_it(self):
        self.write(".migration/ledger/book.read.yaml", "id: book.read\nstatus: migrated\n")
        self.write(".migration/evidence/acceptance-runs/1-1.json", json.dumps({"status": "passed", "ticket": "ABR-304"}))
        self.commit("acceptance")
        self.assertIsNone(self.problem())

    def test_a_passed_record_excuses_only_its_own_tickets_capabilities(self):
        """WSL on #428: the exemption was PR-wide; a reads acceptance mustn't let a write capability through."""
        self.write(".migration/ledger/book.read.yaml", "id: book.read\nstatus: migrated\n")
        self.write(".migration/ledger/book.create.yaml", "id: book.create\nstatus: migrated\n")
        self.write(".migration/evidence/acceptance-runs/1-1.json", json.dumps({"status": "passed", "ticket": "ABR-304"}))
        self.commit("acceptance plus a write")
        msg = self.problem()
        self.assertIn("book.create.yaml", msg)
        self.assertNotIn("book.read.yaml", msg)
        self.write(".migration/evidence/acceptance-runs/2-1.json", json.dumps({"status": "passed", "ticket": "NOPE"}))
        self.commit("an unknown ticket covers nothing")
        self.assertIn("book.create.yaml", self.problem())

    def test_a_record_the_auditors_pr_already_landed_counts(self):
        """The stand-in's order: the Auditor's PR lands the record, the orchestrator's PR moves the ledger."""
        self.write(".migration/evidence/acceptance-runs/1-1.json", json.dumps({"status": "passed", "ticket": "ABR-304"}))
        self.base = self.commit("auditor's PR merged")
        self.write(".migration/ledger/book.read.yaml", "id: book.read\nstatus: migrated\n")
        self.commit("orchestrator's acceptance PR")
        self.assertIsNone(self.problem())

    def test_other_changes_pass(self):
        self.write(".migration/ledger/book.read.yaml", "id: book.read\nstatus: adopted\nnote: verified\n")
        self.write(".migration/ledger/book.new.yaml", "id: book.new\nstatus: migrated\n")
        self.commit("other")
        self.assertIsNone(self.problem())


DRAFT = """# Quirk: tokenless legacy POST returns 500

## Observation
The legacy app throws on a POST without its anti-forgery token.

## Impact
- Ledger capabilities: book.create, book.update
"""


class DeletedDraftTest(AdoptedToMigratedTest):
    """M7 (adopt#35): a Characterizer added a quirk draft, then deleted it and answered the question itself."""

    TITLES = {"o/r#40": "Quirk: tokenless legacy POST returns 500", "o/r#20": "Ruling: ISBN"}

    def problems(self):
        return crc.deleted_draft_problems(self.base, root=str(self.d), head="HEAD", title_of=self.TITLES.get)

    def test_a_draft_added_and_deleted_in_the_branch_fails(self):
        self.write(".migration/quirks/tokenless.md", DRAFT)
        self.commit("draft")
        (self.d / ".migration/quirks/tokenless.md").unlink()
        self.commit("answered it myself")
        out = self.problems()
        self.assertEqual(len(out), 1)
        self.assertIn("book.create, book.update gained no `quirks:` link to an issue titled", out[0])

    def test_linking_other_issues_is_not_opening_it(self):
        """adopt#35: the session added the ruling issues it cited to `quirks:`."""
        self.write(".migration/quirks/tokenless.md", DRAFT)
        self.commit("draft")
        (self.d / ".migration/quirks/tokenless.md").unlink()
        for cap in ("create", "update"):
            self.write(f".migration/ledger/book.{cap}.yaml", f"id: book.{cap}\nstatus: adopted\nquirks:\n  - o/r#20\n")
        self.commit("cited rulings")
        self.assertIn("gained no `quirks:` link", self.problems()[0])

    def test_opened_with_afs_quirk_open_passes(self):
        self.write(".migration/quirks/tokenless.md", DRAFT)
        self.commit("draft")
        (self.d / ".migration/quirks/tokenless.md").unlink()
        self.write(".migration/ledger/book.create.yaml", "id: book.create\nstatus: adopted\nquirks:\n  - o/r#40\n")
        self.write(".migration/ledger/book.update.yaml", "id: book.update\nstatus: adopted\nquirks:\n  - o/r#40\n")
        self.commit("afs-quirk-open")
        self.assertEqual(self.problems(), [])

    def test_one_capability_left_unlinked_fails_and_a_draft_still_present_is_not_this_checks(self):
        self.write(".migration/quirks/tokenless.md", DRAFT)
        self.commit("draft")
        self.assertEqual(self.problems(), [], "still there: the quirk-drafts check covers it")
        (self.d / ".migration/quirks/tokenless.md").unlink()
        self.write(".migration/ledger/book.create.yaml", "id: book.create\nstatus: adopted\nquirks:\n  - o/r#40\n")
        self.commit("half")
        self.assertIn("book.update gained no", self.problems()[0])


class ReturnContractJobPermissionsTest(unittest.TestCase):
    """WSL on #433: the job had only `contents: read`, so in a private repo every issue read returned nothing and a
    properly opened draft failed. The tests inject `title_of`, so only the workflow itself shows it."""

    def test_the_job_can_read_issues(self):
        text = (ROOT / "templates/target/afs-harness-check.yml").read_text()
        job = text[text.index("  return-contract:"):text.index("  verified-merge:")]
        self.assertIn("issues: read", job)
        self.assertIn("GITHUB_TOKEN:", job)


class DecisionMapTest(AdoptedToMigratedTest):
    """M7: neither M7 repo had a `wayfinder:map`; the Planner ran straight after the Analyst (Chart skipped)."""

    def test_a_planner_pr_needs_a_decision_map(self):
        self.write(".migration/returns/9.afs-planner.yaml", "role: afs-planner\n")
        self.commit("plan")
        msg = crc.decision_map_problem(self.base, "o/r", root=str(self.d), lookup=lambda repo: False)
        self.assertIn("no decision map", msg)
        self.assertIsNone(crc.decision_map_problem(self.base, "o/r", root=str(self.d), lookup=lambda repo: True))
        self.assertIn("couldn't be checked",
                      crc.decision_map_problem(self.base, "o/r", root=str(self.d), lookup=lambda repo: None))

    def test_other_roles_need_none(self):
        self.write(".migration/returns/T1.afs-migrator.yaml", "role: afs-migrator\n")
        self.commit("work")
        self.assertIsNone(crc.decision_map_problem(self.base, "o/r", root=str(self.d), lookup=lambda repo: False))
