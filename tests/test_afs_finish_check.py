"""tools/afs-finish-check: the ADR-0034 stop hook, on a throwaway git repo."""
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools/afs-finish-check"


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


class FinishCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self.tmp.name)
        self.origin, self.repo = base / "origin.git", base / "repo"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "init", "-q", "-b", "main", str(self.repo))
        r = self.repo
        mig = r / ".migration"
        (mig / "harness").mkdir(parents=True)
        shutil.copytree(ROOT / "schemas", mig / "harness" / "schemas")
        (mig / "plan").mkdir()
        (mig / "plan" / "booking.md").write_text("# booking\n")
        (mig / "plan" / "booking.tickets.yaml").write_text(yaml.safe_dump({"slice": "booking", "tickets": [
            {"id": "BK-05D", "role": "afs-specialist-migrator", "files": ["src/wizard.py", "templates/wizard/"],
             "blocked_by": []}]}))
        self.profile(enabled=True)
        (r / "README.md").write_text("x\n")
        git(r, "add", "-A")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
        git(r, "remote", "add", "origin", str(self.origin))
        git(r, "push", "-q", "origin", "main")
        git(r, "fetch", "-q", "origin")
        git(r, "checkout", "-q", "-b", "copilot/bk-05d")

    def tearDown(self):
        self.tmp.cleanup()

    def profile(self, enabled, max_blocks=2):
        (self.repo / ".migration" / "profile.yaml").write_text(
            yaml.safe_dump({"self_heal": {"enabled": enabled, "max_blocks": max_blocks}}))

    def write(self, rel, text="x\n"):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_hook(self, session="s1", prompt="Role: `afs-specialist-migrator`, ticket `BK-05D`"):
        env = {**os.environ, "COPILOT_AGENT_PROMPT": prompt}
        env.pop("AFS_TICKET", None)
        r = subprocess.run([sys.executable, str(TOOL), "--hook"], cwd=self.repo, env=env, capture_output=True,
                           text=True, input=json.dumps({"sessionId": session}))
        self.assertEqual(r.returncode, 0, r.stderr)
        return (json.loads(r.stdout) if r.stdout.strip() else None), r.stderr

    def test_missing_return_file_blocks_with_the_fix(self):
        self.write("src/wizard.py")
        out, _ = self.run_hook()
        self.assertEqual(out["decision"], "block")
        self.assertIn(".migration/returns/BK-05D.afs-specialist-migrator.yaml", out["reason"])

    def test_a_writer_that_touched_none_of_its_files_is_sent_back_to_do_the_ticket(self):
        """M7 self-heal drill on adopt: the session stopped before creating its one file; the hook asked only for
        the return, the agent wrote it, and stopped with the work undone."""
        self.write(".migration/evidence/runs/BK-05D.md", "| journal |\n")
        out, _ = self.run_hook()
        self.assertEqual(out["decision"], "block")
        self.assertIn("You changed none of your ticket's files (`src/wizard.py`, `templates/wizard/`)", out["reason"])

    def test_touching_a_ticket_folder_counts_and_adopt_mode_is_exempt(self):
        self.write("templates/wizard/step.html")
        out, _ = self.run_hook()
        self.assertNotIn("none of your ticket's files", (out or {}).get("reason", ""))
        plan = self.repo / ".migration/plan/booking.tickets.yaml"
        doc = yaml.safe_load(plan.read_text())
        doc["tickets"][0]["mode"] = "adopt"
        plan.write_text(yaml.safe_dump(doc))
        (self.repo / "templates/wizard/step.html").unlink()
        out, _ = self.run_hook(session="s2")
        self.assertNotIn("none of your ticket's files", (out or {}).get("reason", ""))

    def test_the_orchestrator_session_is_not_checked_as_a_ticket(self):
        """M7 (adopt): the local orchestrator was checked as a Planner on whatever journal it found, then blocked."""
        self.write(".migration/evidence/runs/BK-05D.md", "| journal |\n")
        env = {**os.environ, "COPILOT_AGENT_PROMPT": "", "AFS_SESSION_ROLE": "afs-program-orchestrator"}
        env.pop("AFS_TICKET", None)
        r = subprocess.run([sys.executable, str(TOOL), "--hook"], cwd=self.repo, env=env, capture_output=True,
                           text=True, input=json.dumps({"sessionId": "orch"}))
        self.assertEqual(r.stdout.strip(), "")
        self.assertIn("the local orchestrator session", r.stderr)
        self.assertFalse((self.repo / ".migration/handoffs").exists())

    def test_a_profile_without_self_heal_is_on_by_default(self):
        """ADR-0034 amendment (M7): on unless the profile opts out."""
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("fc", str(TOOL))
        fc = importlib.util.module_from_spec(importlib.util.spec_from_loader("fc", loader))
        loader.exec_module(fc)
        prof = self.repo / ".migration/profile.yaml"
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            for text, want in (("{}\n", True), ("self_heal: {max_blocks: 3}\n", True),
                               ("self_heal: {enabled: false}\n", False), ("self_heal: {enabled: true}\n", True)):
                prof.write_text(text)
                self.assertEqual(fc.profile_self_heal()[0], want, text)
        finally:
            os.chdir(cwd)

    def commit_all(self, msg="work"):
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)

    def auditor_return(self, verdict, handoff=None):
        self.write(".migration/returns/BK-05D.afs-specialist-migrator.yaml", yaml.safe_dump(
            {"role": "afs-specialist-migrator", "ticket": "BK-05D", "issue": "o/r#291", "verdict": verdict,
             "handoff": handoff, "gates": {"mutation_changed": "n/a: no mutable code changed"}}))

    def accepted_slice(self):
        """An Orchestrator acceptance return already on main, asking for the human check."""
        doc = {"role": "afs-program-orchestrator", "ticket": "LI-ACCEPT2", "issue": "o/r#256", "pr": "o/r#271",
               "phase": 6, "acceptance": {"slice": "library-info", "human_check": "requested", "gates": "all-green"}}
        path = ".migration/returns/LI-ACCEPT2.afs-program-orchestrator.yaml"
        git(self.repo, "checkout", "-q", "main")
        self.write(path, yaml.safe_dump(doc))
        self.commit_all("acceptance")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "checkout", "-q", "-B", "local/LI-SIGNOFF")
        return path, doc

    def signoff_hook(self):
        env = {**os.environ, "COPILOT_AGENT_PROMPT": "**Role:** `afs-program-orchestrator`, ticket `LI-SIGNOFF`"}
        env.pop("AFS_TICKET", None)
        r = subprocess.run([sys.executable, str(TOOL), "--hook"], cwd=self.repo, env=env, capture_output=True,
                           text=True, input=json.dumps({"sessionId": "so"}))
        return r.stdout

    def test_a_signoff_ticket_may_record_the_human_check_in_the_acceptance_return(self):
        """LI-SIGNOFF on the runner: the finish check made the session restore LI-ACCEPT2's return, so its PR
        recorded no result. The human_check fields of an Orchestrator acceptance return are the one exception."""
        path, doc = self.accepted_slice()
        doc["acceptance"]["human_check"] = "passed"
        doc["acceptance"]["human_check_issues"] = []
        self.write(path, yaml.safe_dump(doc))
        self.assertNotIn("another role's or ticket's return", self.signoff_hook())

    def test_any_other_change_to_the_acceptance_return_is_still_refused(self):
        path, doc = self.accepted_slice()
        doc["acceptance"]["human_check"] = "passed"
        doc["acceptance"]["gates"] = "rewritten"
        self.write(path, yaml.safe_dump(doc))
        self.assertIn("another role's or ticket's return", self.signoff_hook())

    def test_a_return_with_no_verdict_and_no_handoff_is_not_finished(self):
        """Synthetic LI-AUDIT2: `verdict: null`, `handoff: null` passed as clean."""
        self.write("src/wizard.py")
        self.auditor_return(None)
        self.commit_all()
        out, _ = self.run_hook()
        self.assertIn("has no `verdict:` and no `handoff:`", (out or {}).get("reason", ""))
        self.auditor_return("complete")
        self.commit_all("verdict")
        out, _ = self.run_hook(session="s2")
        self.assertNotIn("no `verdict:`", (out or {}).get("reason", ""))

    def test_uncommitted_work_is_reported(self):
        self.write("src/wizard.py")
        self.auditor_return("complete")
        out, _ = self.run_hook()
        self.assertIn("You have uncommitted work (2 file(s)", out["reason"])
        self.commit_all()
        out, _ = self.run_hook(session="s2")
        self.assertNotIn("uncommitted work", (out or {}).get("reason", ""))

    def test_the_hooks_own_records_are_not_uncommitted_work(self):
        """LI-AUDIT2 rerun: a block went on asking for the finish check's own record."""
        self.write("src/wizard.py")
        self.auditor_return("complete")
        self.commit_all()
        self.write(".migration/costs/s9.json", "{}")
        self.write(".migration/evidence/finish-check/s9.json", "[]")
        out, _ = self.run_hook()
        self.assertNotIn("uncommitted work", (out or {}).get("reason", ""))

    def test_a_local_session_must_push(self):
        self.write("src/wizard.py")
        self.auditor_return("complete")
        self.commit_all()
        env_hook = lambda s: subprocess.run([sys.executable, str(TOOL), "--hook"], cwd=self.repo, text=True,
                                            capture_output=True, input=json.dumps({"sessionId": s}),
                                            env={**os.environ, "AFS_BASE_REF": "origin/main",
                                                 "COPILOT_AGENT_PROMPT": "Role: `afs-specialist-migrator`, ticket `BK-05D`"})
        r = env_hook("s1")
        self.assertIn("1 commit(s) on this branch aren't pushed", r.stdout)
        git(self.repo, "push", "-q", "-u", "origin", "copilot/bk-05d")
        r = env_hook("s2")
        self.assertNotIn("aren't pushed", r.stdout)

    def test_budget_then_self_check_failed_handoff(self):
        self.write("src/wizard.py")
        self.profile(enabled=True, max_blocks=1)
        first, _ = self.run_hook()
        self.assertEqual(first["decision"], "block")
        second, err = self.run_hook()
        self.assertIsNone(second, "the same failure twice: let it stop")
        self.assertIn("allow (retry budget spent", err)
        handoff = (self.repo / ".migration/handoffs/BK-05D.md").read_text()
        self.assertIn("self-check failed", handoff)
        self.assertIn("### Next step for the next session", handoff)

    def test_disabled_only_reports(self):
        self.write("src/wizard.py")
        self.profile(enabled=False)
        out, err = self.run_hook()
        self.assertIsNone(out)
        self.assertIn("would have blocked", err)

    def test_scope_outside_the_plan_needs_a_handoff(self):
        self.write("src/wizard.py")
        self.write("src/settings.py")
        out, _ = self.run_hook()
        self.assertIn("`src/settings.py`", out["reason"])
        self.assertIn("Don't widen your own scope", out["reason"])

    def test_a_spec_change_by_the_migrator_is_refused_even_with_a_handoff_naming_it(self):
        self.write("src/wizard.py")
        self.write(".migration/spec/booking/wizard.yaml")
        self.write(".migration/handoffs/BK-05D.md", "## Handoff\nspec dispute: .migration/spec/booking/wizard.yaml\n")
        out, _ = self.run_hook()
        self.assertIn("You changed the customer spec: `.migration/spec/booking/wizard.yaml`", out["reason"])
        self.assertIn("spec dispute", out["reason"])
        self.assertNotIn("outside ticket", out["reason"])          # one finding, not two

    def test_the_coupling_guard_reports_and_blocks_only_when_the_profile_says_so(self):
        self.write("src/wizard.py")
        self.write("tests/test_wizard.py", "from src import wizard\n\ndef test_a():\n    assert wizard._steps == []\n")
        out, _ = self.run_hook()
        self.assertNotIn("lean on the code's internals", out["reason"])
        trace = json.loads((self.repo / ".migration/evidence/finish-check/s1.json").read_text())[-1]
        self.assertFalse(trace["test_health"]["block"])
        self.assertIn("`tests/test_wizard.py:4` private access (wizard._steps)", trace["test_health"]["findings"][0])
        prof = self.repo / ".migration/profile.yaml"
        prof.write_text(prof.read_text() + "test_health: {block: true}\n")
        out, _ = self.run_hook(session="s2")
        self.assertIn("Your new tests lean on the code's internals", out["reason"])
        self.assertIn("`# afs: allow-browser <why>`", out["reason"])
        self.assertIn("# afs: allow-mock <why>", out["reason"])

    def snapshot_profile(self):
        (self.repo / ".migration/profile.yaml").write_text(yaml.safe_dump({
            "self_heal": {"enabled": True, "max_blocks": 2},
            "gates": {"tests": [f"{sys.executable} -m pytest -q -p no:cacheprovider"]},
            "data": {"snapshot": ["export"], "snapshot_dir": ".migration/data/snapshot"}}))
        self.write(".migration/data/snapshot/manifest.json", "{}")

    def test_tests_that_need_the_fetched_snapshot_are_sent_back_and_the_folder_is_restored(self):
        self.snapshot_profile()
        self.write("src/wizard.py")
        self.write("tests/test_invariants.py", "import pathlib\n\ndef test_loaded():\n"
                   "    assert pathlib.Path('.migration/data/snapshot/manifest.json').exists()\n")
        out, _ = self.run_hook()
        self.assertIn("Your changed tests pass only with the data snapshot in `.migration/data/snapshot`", out["reason"])
        self.assertIn("committed fixture snapshot", out["reason"])
        self.assertTrue((self.repo / ".migration/data/snapshot/manifest.json").exists())
        self.assertFalse((self.repo / ".migration/data/snapshot.afs-hidden").exists())

    def test_tests_with_a_committed_fixture_pass_and_a_hidden_folder_left_behind_is_restored(self):
        self.snapshot_profile()
        self.write("src/wizard.py")
        self.write("tests/fixtures/snap/manifest.json", "{}")
        self.write("tests/test_invariants.py", "import pathlib\n\ndef test_loaded():\n"
                   "    assert pathlib.Path('tests/fixtures/snap/manifest.json').exists()\n")
        (self.repo / ".migration/data/snapshot").rename(self.repo / ".migration/data/snapshot.afs-hidden")
        out, _ = self.run_hook()
        self.assertNotIn("data snapshot", (out or {}).get("reason", ""))
        self.assertTrue((self.repo / ".migration/data/snapshot/manifest.json").exists())

    def test_an_uncommitted_flaky_record_is_sent_back_to_be_committed(self):
        self.write("src/wizard.py")
        self.write(".migration/evidence/flaky/BK-05D.md", "# Flaky runs: BK-05D\n")
        out, _ = self.run_hook()
        self.assertIn("afs-run recorded a flaky run in `.migration/evidence/flaky/BK-05D.md`", out["reason"])
        git(self.repo, "add", ".migration/evidence/flaky/BK-05D.md")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "flaky record")
        out, _ = self.run_hook(session="s2")
        self.assertNotIn("recorded a flaky run", (out or {}).get("reason", ""))

    def test_a_return_without_a_mutation_score_is_refused_and_n_a_with_a_reason_is_accepted(self):
        self.write("src/wizard.py")
        ret = self.repo / ".migration/returns/BK-05D.afs-specialist-migrator.yaml"
        ret.parent.mkdir(parents=True, exist_ok=True)
        for i, (value, refused) in enumerate(((None, True), ("n/a: no mutable code changed", False), (0.86, False))):
            ret.write_text(yaml.safe_dump({"role": "afs-specialist-migrator", "ticket": "BK-05D",
                                           "gates": {"mutation_changed": value}}))
            out, _ = self.run_hook(session=f"s{i}")
            self.assertEqual("has no `gates.mutation_changed`" in (out or {}).get("reason", ""), refused, value)

    def returned(self, gates, handoff=None):
        ret = self.repo / ".migration/returns/BK-05D.afs-specialist-migrator.yaml"
        ret.parent.mkdir(parents=True, exist_ok=True)
        ret.write_text(yaml.safe_dump({"role": "afs-specialist-migrator", "ticket": "BK-05D", "gates": gates,
                                       "handoff": handoff}))

    def journal(self, *rows):
        self.write(".migration/evidence/runs/BK-05D.md", "# Run journal: BK-05D\n\n| At | Name | Exit |\n|---|---|---|\n"
                   + "".join(f"| {at} | {name} | {code} | 1.0 | `cmd` | `abc` |  |  |\n" for at, name, code in rows))

    def test_a_return_with_a_failing_gate_and_no_handoff_is_refused(self):
        """Eval p5w-r1: the return said mutation_changed 0.667 against 0.8, with no handoff, and was allowed."""
        self.write("src/wizard.py")
        for i, (gates, handoff, refused) in enumerate((
                ({"mutation_changed": 0.667, "idiom": 0}, None, True),
                ({"mutation_changed": 0.86, "idiom": 1}, None, True),
                ({"mutation_changed": 0.86, "crap": 26.0}, None, True),
                ({"mutation_changed": 0.86, "idiom": 0}, None, False),
                ({"mutation_changed": "n/a: no mutable code changed", "idiom": 0}, None, False),
                ({"mutation_changed": 0.667, "idiom": 0}, ".migration/handoffs/BK-05D.md", False))):
            if handoff:
                self.write(".migration/handoffs/BK-05D.md", "## Handoff\n")
            self.returned(gates, handoff)
            out, _ = self.run_hook(session=f"f{i}")
            self.assertEqual("reports failing gates" in (out or {}).get("reason", ""), refused, gates)
            if gates.get("crap") == 26.0:
                self.assertIn("not a score", out["reason"])

    def test_the_profile_minimum_sets_the_mutation_bar(self):
        (self.repo / ".migration" / "profile.yaml").write_text(yaml.safe_dump({
            "self_heal": {"enabled": True, "max_blocks": 2}, "thresholds": {"mutation_score_min": 0.6}}))
        self.write("src/wizard.py")
        self.returned({"mutation_changed": 0.667})
        out, _ = self.run_hook()
        self.assertNotIn("reports failing gates", (out or {}).get("reason", ""))

    def test_a_gate_run_before_the_last_code_edit_is_stale(self):
        """Eval p5w-r2: idiom passed at 01:13, the mutation tests edited the code until 01:26, and CI's ruff failed."""
        self.write("src/wizard.py")
        edited = datetime.datetime(2026, 11, 21, 1, 0, tzinfo=datetime.timezone.utc).timestamp()
        os.utime(self.repo / "src/wizard.py", (edited, edited))
        self.returned({"idiom": 0, "mutation_changed": 0.9})
        self.journal(("2026-11-21T00:50:00+00:00", "idiom-ruff-check", 0),
                     ("2026-11-21T01:05:00+00:00", "mutation-changed-final", 0))
        out, _ = self.run_hook(session="st1")
        self.assertIn("after your last run of `idiom`, so", out["reason"])
        self.journal(("2026-11-21T01:02:00+00:00", "idiom", 0),
                     ("2026-11-21T01:05:00+00:00", "mutation_changed", 0))
        out, _ = self.run_hook(session="st2")
        self.assertNotIn("after your last run", (out or {}).get("reason", ""))

    def test_a_fresh_clone_and_a_differently_named_run_are_not_stale(self):
        # LI-03's finishing session: a fresh clone set every mtime to the checkout time, and its build runs were
        # named final-build and finish-build-2, so a clean build read as stale
        self.write("src/wizard.py")
        git(self.repo, "add", "src/wizard.py")
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "code"], cwd=self.repo,
                       check=True, capture_output=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": "2026-11-21T01:00:00+00:00",
                            "GIT_AUTHOR_DATE": "2026-11-21T01:00:00+00:00"})
        now = datetime.datetime(2026, 11, 21, 4, 0, tzinfo=datetime.timezone.utc).timestamp()
        os.utime(self.repo / "src/wizard.py", (now, now))            # what a checkout does
        self.returned({"build": 0})
        self.journal(("2026-11-21T02:00:00+00:00", "final-build", 0))
        out, _ = self.run_hook(session="fc1")
        self.assertNotIn("after your last run", (out or {}).get("reason", ""))
        self.write("src/wizard.py", "edited\n")                       # an uncommitted edit, after these runs
        edit = datetime.datetime(2026, 11, 21, 3, 0, tzinfo=datetime.timezone.utc).timestamp()
        os.utime(self.repo / "src/wizard.py", (edit, edit))
        self.journal(("2026-11-21T02:00:00+00:00", "final-build", 0), ("2026-11-21T03:30:00+00:00", "rebuild", 0))
        out, _ = self.run_hook(session="fc2")
        self.assertIn("after your last run of `build`", out["reason"], "`rebuild` isn't a build run")
        self.assertIn("--name final-build", out["reason"])

    def test_gate_names_match_whole_words(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_finish_check_w", str(TOOL))
        fc = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_finish_check_w", loader))
        loader.exec_module(fc)
        for run in ("build", "build_again", "final_build", "finish_build_2"):
            self.assertTrue(fc.names_gate(run, "build"), run)
        for run in ("rebuild", "builder", "spec_rebuild"):
            self.assertFalse(fc.names_gate(run, "build"), run)
        self.assertTrue(fc.names_gate("mutation_changed_final", "mutation_changed"))

    def test_shared_test_files_from_the_profile_are_in_every_tickets_scope(self):
        (self.repo / ".migration" / "profile.yaml").write_text(yaml.safe_dump({
            "self_heal": {"enabled": True, "max_blocks": 2},
            "target": {"shared_test_files": ["tests/conftest.py"]}}))
        self.write("src/wizard.py")
        self.write("tests/conftest.py", "import pytest\n")
        self.write("tests/other/conftest.py", "import pytest\n")
        out, _ = self.run_hook()
        reason = (out or {}).get("reason", "")
        self.assertNotIn("`tests/conftest.py`", reason)
        self.assertIn("`tests/other/conftest.py`", reason, "only the listed files, not any conftest")

    def test_operator_scope_line_in_the_issue_allows_a_file(self):
        self.write("src/settings.py")
        prompt = "Role: `afs-specialist-migrator`, ticket `BK-05D`\nAFS-SCOPE: `src/settings.py`\n"
        out, _ = self.run_hook(prompt=prompt)
        # the scope finding doesn't name it (the uncommitted-work finding may: these tests don't commit)
        self.assertNotIn("outside ticket", (out or {}).get("reason", ""))

    def test_folder_scope_and_own_records_pass(self):
        self.write("templates/wizard/origin.html")
        self.write(".migration/evidence/runs/BK-05D.md", "| UTC | Gate |\n")
        self.write(".migration/returns/BK-05D.afs-specialist-migrator.yaml",
                   "role: afs-specialist-migrator\nticket: BK-05D\nissue: o/r#291\n")
        out, err = self.run_hook()
        reason = (out or {}).get("reason", "")
        self.assertNotIn("outside", reason)
        self.assertNotIn("No return file", reason)

    def test_return_reporting_a_handoff_must_commit_it(self):
        self.write("src/wizard.py")
        self.write(".migration/returns/BK-05D.afs-specialist-migrator.yaml",
                   "role: afs-specialist-migrator\nticket: BK-05D\nissue: o/r#291\nhandoff: .migration/handoffs/BK-05D.md\n")
        out, _ = self.run_hook()
        self.assertIn("reports a handoff", out["reason"])

    def test_each_run_leaves_a_committed_trace(self):
        self.write("src/wizard.py")
        self.run_hook(session="abc")
        trace = json.loads((self.repo / ".migration/evidence/finish-check/abc.json").read_text())
        self.assertEqual(trace[0]["decision"], "block")
        self.assertEqual(trace[0]["ticket"], "BK-05D")

    def test_role_defaults_to_the_plans(self):
        self.write("src/wizard.py")
        self.write(".migration/evidence/runs/BK-05D.md", "| UTC | Gate |\n")
        out, _ = self.run_hook(prompt="")
        self.assertIn("BK-05D.afs-specialist-migrator.yaml", out["reason"])

    def test_scope_lines_come_from_the_transcript_when_the_env_is_empty(self):
        self.write("src/wizard.py")
        self.write("src/settings.py")
        log = self.repo.parent / "events.jsonl"
        log.write_text(json.dumps({"type": "session.start", "data": {}}) + "\n" + json.dumps(
            {"type": "user.message", "data": {"content": "ticket `BK-05D`\nAFS-SCOPE: src/settings.py\n"}}) + "\n")
        env = {**os.environ, "COPILOT_AGENT_PROMPT": ""}
        r = subprocess.run([sys.executable, str(TOOL), "--hook"], cwd=self.repo, env=env, capture_output=True,
                           text=True, input=json.dumps({"sessionId": "t1", "transcriptPath": str(log)}))
        out = json.loads(r.stdout)
        self.assertNotIn("outside ticket", out["reason"])
        trace = json.loads((self.repo / ".migration/evidence/finish-check/t1.json").read_text())
        self.assertEqual((trace[0]["prompt_from"], trace[0]["scope_lines"]), ("transcript", ["src/settings.py"]))

    def test_verifier_on_a_stacked_branch_in_a_single_branch_clone(self):
        # pilot DM-05F, 2026-11-07: the Migrator's commits on the base branch were charged to the Verifier,
        # and the Migrator's return file made the hook take the Migrator's role.
        r = self.repo
        git(r, "checkout", "-q", "-b", "copilot/bk-05d-work")
        self.write("src/wizard.py")
        self.write(".migration/returns/BK-05D.afs-specialist-migrator.yaml",
                   "role: afs-specialist-migrator\nticket: BK-05D\nissue: o/r#291\n")
        git(r, "add", "-A")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "migrator work")
        git(r, "push", "-q", "origin", "copilot/bk-05d-work")
        git(r, "checkout", "-q", "-b", "copilot/bk-05d-verify")
        git(r, "update-ref", "-d", "refs/remotes/origin/copilot/bk-05d-work")   # the clone doesn't track the base
        self.write("tests/test_wizard_extra.py")
        self.write(".migration/returns/BK-05D.afs-verifier.yaml", "role: afs-verifier\nticket: BK-05D\nissue: o/r#353\n")
        git(r, "add", "-A")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "verifier work")
        out, _ = self.run_hook(session="v1", prompt="**Role:** `afs-verifier`. Verify ticket #291 (`BK-05D`) after "
                                                    "`afs-specialist-migrator` finished.")
        trace = json.loads((r / ".migration/evidence/finish-check/v1.json").read_text())[0]
        self.assertEqual(trace["role"], "afs-verifier")
        self.assertNotIn("src/wizard.py", trace["changed"])
        self.assertNotIn(".migration/returns/BK-05D.afs-specialist-migrator.yaml", trace["changed"])
        self.assertNotIn("outside", (out or {}).get("reason", ""))

    def test_another_roles_return_must_be_restored(self):
        r = self.repo
        self.write(".migration/returns/BK-05D.afs-specialist-migrator.yaml", "role: afs-specialist-migrator\npr: 343\n")
        git(r, "add", "-A")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "migrator")
        git(r, "push", "-q", "origin", "copilot/bk-05d")
        git(r, "checkout", "-q", "-b", "copilot/bk-05d-verify")
        self.write(".migration/returns/BK-05D.afs-specialist-migrator.yaml", "role: afs-specialist-migrator\npr: 999\n")
        self.write(".migration/returns/BK-05D.afs-verifier.yaml", "role: afs-verifier\nticket: BK-05D\n")
        out, _ = self.run_hook(session="o1", prompt="**Role:** `afs-verifier`. Verify `BK-05D`.")
        self.assertIn("another role's or ticket's return", out["reason"])
        self.assertIn("BK-05D.afs-specialist-migrator.yaml", out["reason"])
        # put back exactly: no longer a finding, even though a commit touched it
        self.write(".migration/returns/BK-05D.afs-specialist-migrator.yaml", "role: afs-specialist-migrator\npr: 343\n")
        out, _ = self.run_hook(session="o2", prompt="**Role:** `afs-verifier`. Verify `BK-05D`.")
        self.assertNotIn("another role", (out or {}).get("reason", ""))

    def test_a_file_added_and_removed_again_is_not_a_change(self):
        r = self.repo
        self.write("notes/stray.md")
        git(r, "add", "-A")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "stray")
        (r / "notes/stray.md").unlink()
        git(r, "add", "-A")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "removed")
        self.write("src/wizard.py")
        out, _ = self.run_hook(session="n1")
        self.assertNotIn("stray.md", (out or {}).get("reason", ""))

    def test_main_merged_into_a_stacked_branch_is_not_the_sessions_work(self):
        r = self.repo
        git(r, "checkout", "-q", "main")
        self.write("src/other_slice.py")
        git(r, "add", "-A")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "another slice on main")
        git(r, "push", "-q", "origin", "main")
        git(r, "checkout", "-q", "copilot/bk-05d")
        git(r, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-edit", "main")
        self.write("src/wizard.py")
        out, _ = self.run_hook(session="m1")
        self.assertNotIn("other_slice.py", (out or {}).get("reason", ""))

    def test_main_moving_on_during_the_session_is_not_its_work(self):
        # pilot 2026-11-08: BK-05F merged to main while DM-AUDIT ran; its return was charged to DM-AUDIT
        r = self.repo
        other = pathlib.Path(self.tmp.name) / "other"
        git(r.parent, "clone", "-q", str(self.origin), str(other))
        (other / ".migration/returns").mkdir(parents=True, exist_ok=True)
        (other / ".migration/returns/BK-05F.afs-specialist-migrator.yaml").write_text("role: afs-specialist-migrator\n")
        git(other, "add", "-A")
        git(other, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "BK-05F lands on main")
        git(other, "push", "-q", "origin", "main")
        git(r, "fetch", "-q", "origin")          # the session's clone sees main's new tip, which it doesn't contain
        self.write("src/wizard.py")
        out, _ = self.run_hook(session="mm1")
        trace = json.loads((r / ".migration/evidence/finish-check/mm1.json").read_text())[0]
        self.assertNotIn(".migration/returns/BK-05F.afs-specialist-migrator.yaml", trace["changed"])
        self.assertNotIn("another role", (out or {}).get("reason", ""))

    def test_unknown_session_is_allowed(self):
        self.write("notes.txt")
        out, err = self.run_hook(prompt="fix a typo")
        self.assertIsNone(out)
        self.assertIn("no ticket/role", err)

    def test_manual_run_exit_code(self):
        self.write("src/wizard.py")
        r = subprocess.run([sys.executable, str(TOOL), "--ticket", "BK-05D", "--role", "afs-specialist-migrator"],
                           cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("[mechanical]", r.stdout)
        self.assertIn("AFS-TOOL afs-finish-check exit=1", r.stderr)


if __name__ == "__main__":
    unittest.main()


class IdentifyTicketTest(unittest.TestCase):
    """Synthetic #208: HM-SIGNOFF added its return and edited HM-ACCEPT's; it was taken for HM-ACCEPT, so its own
    return looked out of scope and the session deleted it, twice."""

    def setUp(self):
        import argparse
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_finish_check", str(TOOL))
        self.fc = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_finish_check", loader))
        loader.exec_module(self.fc)
        self.args = argparse.Namespace(ticket=None, role=None)
        self.changed = [".migration/returns/HM-ACCEPT.afs-program-orchestrator.yaml",
                        ".migration/returns/HM-SIGNOFF.afs-program-orchestrator.yaml"]
        os.environ.pop("AFS_TICKET", None)
        os.environ.pop("AFS_ROLE", None)

    def test_the_ticket_the_issue_declares_wins(self):
        prompt = "**Role:** `afs-program-orchestrator`, ticket `HM-SIGNOFF`. Edit HM-ACCEPT's return."
        self.fc.added_paths = lambda: []
        self.assertEqual(self.fc.identify(self.args, self.changed, prompt), ("HM-SIGNOFF", "afs-program-orchestrator"))
        prompt = "**Ticket:** `HM-SIGNOFF`. **Role:** `afs-program-orchestrator`."
        self.assertEqual(self.fc.identify(self.args, self.changed, prompt)[0], "HM-SIGNOFF")

    def test_without_a_declaration_the_added_return_beats_a_modified_one(self):
        self.fc.added_paths = lambda: [".migration/returns/HM-SIGNOFF.afs-program-orchestrator.yaml"]
        self.assertEqual(self.fc.identify(self.args, self.changed, "")[0], "HM-SIGNOFF")
        self.fc.added_paths = lambda: []
        self.assertEqual(self.fc.identify(self.args, self.changed, "")[0], "HM-ACCEPT")   # the old order, unchanged


class EntryPointsTest(unittest.TestCase):
    """ADR-0094: a session that adds routes no slice owns hears it before it finishes, not at acceptance."""

    def setUp(self):
        import importlib.machinery
        import importlib.util
        import types
        loader = importlib.machinery.SourceFileLoader("afs_finish_check_ep", str(TOOL))
        self.fc = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_finish_check_ep", loader))
        loader.exec_module(self.fc)
        self.fc.base_points = lambda branch: ["abc"]
        self.fc.git = lambda *a: "1700000000" if a[0] == "show" else "work"
        self.calls = []

        def run(cmd, **kw):
            self.calls.append(cmd)
            return types.SimpleNamespace(returncode=self.code, stdout=self.out, stderr="")
        self.fc.subprocess = types.SimpleNamespace(run=run)

    def test_new_unowned_endpoints_are_named(self):
        self.code, self.out = 1, ("::error file=src/a/urls.py::endpoint=GET /about is new in this PR and owned by no "
                                  "slice: list it\n::error file=src/a/urls.py::endpoint=HEAD /about/ is new in this PR "
                                  "and owned by no slice: list it\nAFS-RESULT gate=entry-points\n")
        self.assertEqual(self.fc.unowned_new_entry_points(["src/a/urls.py"]),
                         ["endpoint=GET /about", "endpoint=HEAD /about/"])
        self.assertEqual(self.calls[0][-2:], ["--base", "abc"])

    def test_a_clean_or_broken_check_adds_nothing(self):
        for code in (0, 2):
            self.code, self.out = code, ""
            self.assertEqual(self.fc.unowned_new_entry_points(["src/a/urls.py"]), [])

    def test_only_harness_files_changed_skips_the_check(self):
        self.code, self.out = 1, "::error file=x::endpoint=GET /x is new in this PR"
        self.assertEqual(self.fc.unowned_new_entry_points([".migration/returns/X.yaml"]), [])
        self.assertEqual(self.calls, [])


class OtherSessionsRecords(unittest.TestCase):
    """M7: the orchestrator's untracked journal in the shared clone blocked the Planner's finish check."""

    def test_another_tickets_untracked_journal_isnt_this_sessions_work(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_finish_check_o", str(TOOL))
        fc = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_finish_check_o", loader))
        loader.exec_module(fc)
        d = pathlib.Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        (d / ".migration/evidence/runs").mkdir(parents=True)
        (d / ".migration/evidence/runs/write-merge-handoff-70.md").write_text("orchestrator journal")
        (d / ".migration/evidence/runs/BWC-102.md").write_text("mine")
        (d / "src.cs").write_text("work")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            dirty = fc.uncommitted("BWC-102")
        finally:
            os.chdir(cwd)
        self.assertIn(".migration/evidence/runs/BWC-102.md", dirty)
        self.assertIn("src.cs", dirty)
        self.assertNotIn(".migration/evidence/runs/write-merge-handoff-70.md", dirty)
