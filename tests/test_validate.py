#!/usr/bin/env python3
"""Schema tests: the samples are valid, and every invalid fixture fails with its expected error."""
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
VALIDATE = ROOT / "tools" / "validate.py"
INVALID = ROOT / "tests" / "fixtures" / "invalid"


def run(folder, *extra):
    return subprocess.run([sys.executable, str(VALIDATE), *extra, str(folder)], capture_output=True, text=True)


class ValidateTest(unittest.TestCase):
    def test_samples_are_valid(self):
        r = run(ROOT / "templates" / "migration", "--sample")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_invalid_fixtures_fail_for_the_right_reason(self):
        cases = [line.split("\t", 1) for line in (INVALID / "expected.tsv").read_text().splitlines() if line]
        self.assertTrue(cases)
        listed = {name for name, _ in cases}
        on_disk = {p.name for p in INVALID.iterdir() if p.is_dir()}
        self.assertEqual(listed, on_disk, "every fixture folder needs an expected.tsv row")
        for name, expected in cases:
            with self.subTest(fixture=name):
                r = run(INVALID / name, "--sample")
                self.assertEqual(r.returncode, 1, f"{name} should be invalid")
                self.assertIn(expected, r.stderr)



sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import validate as validate_mod  # noqa: E402


class SourceLockTest(unittest.TestCase):
    """ADR-0076: source.lock agrees with the profile's source, which bootstrap writes it from."""
    PROFILE = {"source": {"repo": "o/t", "sha": "a" * 40, "path": "legacy"}}

    def errors(self, lock_text):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            folder = pathlib.Path(d)
            (folder / "source.lock").write_text(lock_text)
            errs = []
            validate_mod.check_source_lock(folder, self.PROFILE, errs)
            return errs

    def test_a_lock_written_from_the_profile_passes(self):
        self.assertEqual(self.errors(f"# pinned\nrepo: o/t\nsha: {'a' * 40}\npath: legacy\n"), [])

    def test_a_lock_edited_alone_fails_and_says_how_to_re_pin(self):
        errs = self.errors(f"repo: o/t\nsha: {'b' * 40}\npath: legacy\n")
        self.assertEqual(len(errs), 1)
        self.assertIn("profile's source.sha", errs[0])
        self.assertIn("re-running bootstrap", errs[0])


class ThresholdTest(unittest.TestCase):
    """A gate command's own limit must equal the profile threshold (pilot drill: --max 30 hid a threshold of 0)."""
    CMD = "python .migration/harness/tools/crap.py runs/lizard.csv --lcov runs/crap.lcov --max {}"

    def errors(self, limit, cmd_max):
        errs = []
        validate_mod.check_thresholds("profile.yaml", {"thresholds": {"crap_max_per_method": limit},
                                                       "gates": {"crap": ["lizard --csv src", self.CMD.format(cmd_max)]}}, errs)
        return errs

    def test_equal_limits_pass(self):
        self.assertEqual(self.errors(30, 30), [])

    def test_different_limits_fail(self):
        self.assertEqual(len(self.errors(0, 30)), 1)

    def test_a_gate_without_its_own_limit_passes(self):
        errs = []
        validate_mod.check_thresholds("p", {"thresholds": {"crap_max_per_method": 30}, "gates": {"crap": ["crap.py x"]}}, errs)
        self.assertEqual(errs, [])


class TierAUsedTest(unittest.TestCase):
    """ADR-0005, M7 adopt#16: with tier A available, a Characterizer return at tier B says why."""
    def errs(self, tier, **doc):
        import tempfile
        d = pathlib.Path(tempfile.mkdtemp())
        if tier:
            (d / "capabilities.yaml").write_text(f"characterization: {{tier: {tier}}}\n")
        out = []
        validate_mod.check_tier_a_used(d, d / "returns/x.yaml",
                                       {"role": "afs-characterizer", "tier_used": {"A": 0, "B": 2, "C": 0}, **doc}, out)
        return out

    def test_tier_b_when_the_migration_has_a_is_rejected(self):
        out = self.errs("A")
        self.assertEqual(len(out), 1)
        self.assertIn("tier_a_skipped", out[0])
        self.assertTrue(self.errs("A", tier_a_skipped="  "))

    def test_the_reason_is_documented_where_the_characterizer_reads_it(self):
        """WSL on #427. The schema is generated from the agents' contract blocks, where every key is required, so
        `tier_a_skipped` is an extra key (allowed) that this rule checks; the characterization reference names it
        (the agent file is at its context budget)."""
        ref = (pathlib.Path(validate_mod.__file__).parent.parent
               / "skills/afs-migration-contract/references/characterization.md").read_text()
        self.assertIn('`tier_a_skipped: "<why>"`', ref)

    def test_a_reason_tier_a_used_or_no_tier_a_passes(self):
        self.assertEqual(self.errs("A", tier_a_skipped="no HTTP boundary: a batch job with no input file"), [])
        self.assertEqual(self.errs("A", tier_used={"A": 3, "B": 0, "C": 0}), [])
        self.assertEqual(self.errs("B"), [])
        self.assertEqual(self.errs(None), [])
        out = []
        validate_mod.check_tier_a_used(pathlib.Path("."), "r.yaml", {"role": "afs-migrator"}, out)
        self.assertEqual(out, [])


class TierAttemptTest(unittest.TestCase):
    """ADR-0005 amendment: tier C only after the tier-B recipe was tried (SY-01B rated a source C from a failed
    `mvn package` alone, though its tested code compiles from source)."""
    def errs(self, **doc):
        out = []
        validate_mod.check_tier_attempt("r.yaml", {"role": "afs-bootstrapper", **doc}, out)
        return out

    def test_tier_c_without_an_attempt_is_rejected(self):
        self.assertTrue(self.errs(characterization_tier="C"))
        self.assertTrue(self.errs(characterization_tier="C", tier_b_attempt=None))
        self.assertTrue(self.errs(characterization_tier="C", tier_b_attempt="mvn package failed"))
        self.assertIn("tier-B recipe", self.errs(characterization_tier="C")[0])

    def test_tier_c_with_an_attempt_or_no_code_passes(self):
        self.assertEqual(self.errs(characterization_tier="C",
                                   tier_b_attempt="ran: javac -sourcepath src -implicit:class T.java -> 40 errors"), [])
        self.assertEqual(self.errs(characterization_tier="C", tier_b_attempt="no code: specs and CSV samples"), [])

    def test_other_tiers_and_roles_are_not_affected(self):
        self.assertEqual(self.errs(characterization_tier="A"), [])
        self.assertEqual(self.errs(characterization_tier="B"), [])
        out = []
        validate_mod.check_tier_attempt("r.yaml", {"role": "afs-verifier", "characterization_tier": "C"}, out)
        self.assertEqual(out, [])

    def test_the_proof_lives_in_the_capability_checklist(self):
        # ADR-0046: the Bootstrapper folded into the orchestrator; capabilities.yaml carries the tier-C proof.
        out = []
        validate_mod.check_tier_attempt(".migration/capabilities.yaml", {"characterization": {"tier": "C"}}, out)
        self.assertIn("tier-B recipe", out[0])
        out = []
        validate_mod.check_tier_attempt(".migration/capabilities.yaml", {"characterization": {
            "tier": "C", "tier_b_attempt": "no code: specs only"}}, out)
        self.assertEqual(out, [])


class ShallowHistoryTest(unittest.TestCase):
    """A shallow clone can't prove a pre-rule return's exemption; the error must say so (pilot BK-04 restart)."""
    def test_detects_a_shallow_clone(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            run = lambda *a, cwd: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd,
                                                 check=True, capture_output=True)
            src, dst = pathlib.Path(d) / "src", pathlib.Path(d) / "dst"
            src.mkdir()
            run("init", "-q", "-b", "main", cwd=src)
            for i in range(3):
                run("commit", "-q", "--allow-empty", "-m", f"c{i}", cwd=src)
            run("clone", "-q", "--depth", "1", src.as_uri(), str(dst), cwd=d)
            self.assertTrue(validate_mod.shallow_history(dst))
            self.assertFalse(validate_mod.shallow_history(src))


class ComponentReferenceTest(unittest.TestCase):
    """ADR-0018 amendment: a migrated ledger entry's target components name code that exists. Synthetic LL-02
    moved its use cases behind ports and left `src.loans.services.lend_loan` in the ledger; the circulation
    audit (LC-AUDIT) found it as `misplaced`, and nothing failed on the PR that caused it."""
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        files = {
            "src/loans/__init__.py": "",
            "src/loans/services.py": "class LoanApplication:\n    def lend(self):\n        pass\n\nVALUE = 1\n",
            "src/shop/views.py": "def create_dialog_views(x):\n    return x\n",
            "templates/tracking/result.html": "<p/>\n",
            "Makefile": "run:\n\tpython manage.py runserver\n",
        }
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def problems(self, *components, status="migrated"):
        errors = []
        validate_mod.check_components(self.root, "ledger/x.yaml",
                                      {"status": status, "target": {"components": list(components)}}, errors)
        return errors

    def test_existing_references_in_every_form_pass(self):
        self.assertEqual(self.problems(
            "src.loans.services.LoanApplication.lend", "loans.services.LoanApplication", "loans.services.VALUE",
            "loans", "templates.tracking.result", "templates/tracking/", "src/shop/views.py:create_dialog_views",
            "src/shop/views.py::create_dialog_views", "Makefile.run", "Leaflet 1.7.1 with OpenStreetMap tiles"), [])

    def test_a_function_moved_behind_a_port_is_stale(self):
        errors = self.problems("src.loans.services.lend_loan")
        self.assertEqual(len(errors), 1)
        self.assertIn("no 'lend_loan' in src/loans/services.py (stale reference)", errors[0])

    def test_a_missing_method_module_or_file_is_stale(self):
        errors = self.problems("src.loans.services.LoanApplication.return_loan", "src.loans.repository.Repo",
                               "templates/missing.html", "src/shop/views.py:gone", "Makefile.deploy")
        self.assertEqual(len(errors), 5, errors)

    def test_entries_not_yet_migrated_are_not_held_to_their_components(self):
        self.assertEqual(self.problems("src.loans.services.future_thing", status="in-progress"), [])

class VerifierVerdictTest(unittest.TestCase):
    """Phase 3e: the verdict follows the findings, and a serious finding carries evidence."""

    def setUp(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "tools"))
        import validate
        self.validate = validate
        self.tmp = tempfile.TemporaryDirectory()
        self.mig = pathlib.Path(self.tmp.name) / ".migration"
        (self.mig / "evidence/runs").mkdir(parents=True)
        (self.mig / "returns").mkdir()
        (self.mig / "evidence/runs/T-1.md").write_text(
            "# Run journal: T-1\n\n| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "| 2026-11-17T01:00:00+00:00 | layering | 1 | 0.2 | `python check_layers.py` | `abc` | x | |\n"
            "| 2026-11-17T01:01:00+00:00 | tests | 0 | 3.0 | `pytest -q` | `def` | | |\n")

    def tearDown(self):
        self.tmp.cleanup()

    def errors(self, **doc):
        ret = {"role": "afs-verifier", "ticket": "T-1", "verdict": "pass", "findings": [], "tests_added": []}
        ret.update(doc)
        path = self.mig / "returns/T-1.afs-verifier.yaml"
        path.write_text("x\n")
        errs = []
        self.validate.check_verifier_return(self.mig, path, ret, errs)
        return errs

    def test_pass_with_no_serious_finding_is_fine(self):
        self.assertEqual(self.errors(findings=[{"severity": "minor", "where": "a.py:1", "what": "naming"}]), [])

    def test_pass_with_a_major_finding_is_refused(self):
        errs = self.errors(findings=[{"severity": "major", "where": "a.py:1", "what": "x", "evidence": "run: layering"}])
        self.assertTrue(any("verdict pass with 1" in e for e in errs), errs)

    def test_changes_required_needs_a_serious_finding(self):
        # eval b3c LL-04 r1: changes-required with no major or blocker finding.
        errs = self.errors(verdict="changes-required",
                           findings=[{"severity": "minor", "where": "a.py:1", "what": "x"}])
        self.assertTrue(any("no blocker or major finding" in e for e in errs), errs)

    def test_a_serious_finding_needs_evidence(self):
        errs = self.errors(verdict="changes-required",
                           findings=[{"severity": "major", "where": "a.py:1", "what": "htmx doesn't swap 4xx"}])
        self.assertTrue(any("has no `evidence`" in e for e in errs), errs)

    def test_evidence_by_test_or_failing_run(self):
        ok = self.errors(verdict="changes-required", tests_added=["tests/x/test_a.py::test_rejects_ineligible"],
                         findings=[{"severity": "major", "where": "views.py:40", "what": "eligibility in the view",
                                    "evidence": "tests/x/test_a.py::test_rejects_ineligible"},
                                   {"severity": "blocker", "where": "routing.py:1", "what": "Http404 in a use case",
                                    "evidence": "run: layering"}])
        self.assertEqual(ok, [])
        errs = self.errors(verdict="changes-required",
                           findings=[{"severity": "major", "where": "a.py:1", "what": "x", "evidence": "run: tests"},
                                     {"severity": "major", "where": "b.py:1", "what": "y",
                                      "evidence": "tests/test_b.py::test_y"}])
        self.assertTrue(any("no failing run" in e for e in errs), errs)
        self.assertTrue(any("isn't in tests_added" in e for e in errs), errs)

    def test_blocked_names_the_gate(self):
        errs = self.errors(verdict="blocked", findings=[])
        self.assertTrue(any("blocked_reason" in e for e in errs), errs)
        errs = self.errors(verdict="blocked", blocked_reason="a serious defect")
        self.assertTrue(any("blocked_reason" in e for e in errs), errs)
        self.assertEqual(self.errors(verdict="blocked",
                                     blocked_reason="mutation_changed: the run was interrupted at 40 of 120 mutants"),
                         [])

    def test_inherited_defects_are_reported_apart(self):
        # Operator ruling 2026-11-17 (eval v3e LL-04): a defect from an earlier ticket never changes the verdict.
        ok = self.errors(verdict="pass", inherited=[{"where": "config/settings.py:117", "origin": "LL-01",
                                                     "what": "STATICFILES_DIRS unset; tailwind.css 404s",
                                                     "evidence": "run: about-stylesheet"}])
        self.assertEqual(ok, [])
        errs = self.errors(verdict="pass", inherited=[{"where": "config/settings.py:117", "what": "x"}])
        self.assertTrue(any("`origin`" in e for e in errs), errs)

    def test_a_handoff_or_another_role_is_not_checked(self):
        self.assertEqual(self.errors(verdict="changes-required", handoff=".migration/handoffs/T-1.md"), [])
        self.assertEqual(self.errors(role="afs-migrator", verdict="changes-required"), [])


class VerifierRulesTest(unittest.TestCase):
    """Phase 3e: the Verifier proves where each business rule is enforced (eval v3h, BK-05F)."""

    def setUp(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "tools"))
        import validate
        self.validate = validate
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name)
        self.mig = self.repo / ".migration"
        (self.mig / "plan").mkdir(parents=True)
        (self.mig / "returns").mkdir()
        (self.mig / "plan/booking.tickets.yaml").write_text(
            "slice: booking\ntickets:\n  - id: BK-05F\n    capabilities: [booking.routing-assign, booking.screen-route]\n")
        t = self.repo / "tests/booking/test_routing.py"
        t.parent.mkdir(parents=True)
        t.write_text("def test_assign_route_rejects_out_of_spec_itinerary():\n    pass\n")

    def tearDown(self):
        self.tmp.cleanup()

    TEST = "tests/booking/test_routing.py::test_assign_route_rejects_out_of_spec_itinerary"

    def errors(self, **doc):
        ret = {"role": "afs-verifier", "ticket": "BK-05F", "verdict": "pass", "findings": []}
        ret.update(doc)
        errs = []
        self.validate.check_verifier_rules(self.mig, self.mig / "returns/BK-05F.afs-verifier.yaml", ret, errs)
        return errs

    def rule(self, **kw):
        r = {"capability": "booking.routing-assign", "rule": "only an itinerary that satisfies the route "
             "specification is assigned", "use_case": "CargoRouting.assign_route", "test": self.TEST,
             "enforced": True}
        r.update(kw)
        return r

    def test_every_capability_is_covered(self):
        self.assertEqual(self.errors(rules=[self.rule()], no_rules={"booking.screen-route": "renders only"}), [])
        errs = self.errors(rules=[self.rule()])
        self.assertTrue(any("booking.screen-route" in e for e in errs), errs)

    def test_rules_are_required(self):
        errs = self.errors()
        self.assertTrue(any("list `rules`" in e for e in errs), errs)

    def test_an_unenforced_rule_needs_a_serious_finding_citing_its_test(self):
        # eval v3h BK-05F: the eligibility rule sat in the view.
        nr = {"booking.screen-route": "renders only"}
        errs = self.errors(rules=[self.rule(enforced=False)], no_rules=nr)
        self.assertTrue(any("isn't enforced" in e for e in errs), errs)
        ok = self.errors(verdict="changes-required", rules=[self.rule(enforced=False)], no_rules=nr,
                         findings=[{"severity": "major", "where": "views.py:36", "what": "eligibility in the view",
                                    "evidence": self.TEST}])
        self.assertEqual(ok, [])

    def test_the_test_must_exist(self):
        errs = self.errors(rules=[self.rule(test="tests/booking/test_routing.py::test_missing")],
                           no_rules={"booking.screen-route": "renders only"})
        self.assertTrue(any("isn't in the repository" in e for e in errs), errs)

    def test_the_migrator_proves_its_own_rules(self):
        # ADR-0045: no Verifier follows the Migrator, so its return carries the use-case tests itself.
        nr = {"booking.screen-route": "renders only"}
        errs = self.errors(role="afs-migrator")
        self.assertTrue(any("list `rules`" in e for e in errs), errs)
        self.assertEqual(self.errors(role="afs-migrator", rules=[self.rule()], no_rules=nr), [])

    def test_the_migrator_moves_an_unenforced_rule_instead_of_reporting_it(self):
        errs = self.errors(role="afs-migrator", rules=[self.rule(enforced=False)],
                           no_rules={"booking.screen-route": "renders only"},
                           findings=[{"severity": "major", "evidence": self.TEST}])
        self.assertTrue(any("move the rule into the use case" in e for e in errs), errs)

    def test_csharp_and_java_test_methods_are_found(self):
        """M7: BCR-102's xUnit tests were 'not in the repository': only Python's `def` was recognized."""
        cs = self.repo / "tests/BookCatalog.Functions.Tests/BookQueriesTests.cs"
        cs.parent.mkdir(parents=True)
        cs.write_text("public class BookQueriesTests\n{\n    [Fact]\n"
                      "    public async Task ListAsync_returns_active_books_by_title()\n    {\n    }\n}\n")
        java = self.repo / "src/test/java/RoutingTest.java"
        java.parent.mkdir(parents=True)
        java.write_text("class RoutingTest {\n  @Test\n  void assignRejectsOutOfSpec() {}\n}\n")
        ok = self.validate.test_exists
        self.assertTrue(ok(self.repo, f"{cs.relative_to(self.repo)}::ListAsync_returns_active_books_by_title"))
        self.assertTrue(ok(self.repo, f"{cs.relative_to(self.repo)}::BookQueriesTests.ListAsync_returns_active_books_by_title"))
        self.assertTrue(ok(self.repo, f"{java.relative_to(self.repo)}::assignRejectsOutOfSpec"))
        self.assertFalse(ok(self.repo, f"{cs.relative_to(self.repo)}::Nope"))
        self.assertFalse(ok(self.repo, f"{cs.relative_to(self.repo)}::ListAsync"))    # a prefix isn't the method

    def test_a_rule_the_ticket_doesnt_build_is_deferred_with_the_decision_that_scoped_it_out(self):
        """M7: a read-only slice's Migrator had to mark an entity's write rules enforced, or fail validation."""
        deferred = {"capability": "booking.screen-route", "ledger_rule": "title-required",
                    "deferred": "a write rule; this slice is read-only", "approval": "o/t#15"}
        self.assertEqual(self.errors(role="afs-migrator", rules=[self.rule(), deferred]), [])
        bad = dict(deferred, approval="the operator said so")
        self.assertTrue(any("is deferred: it needs" in e for e in self.errors(role="afs-migrator",
                                                                            rules=[self.rule(), bad])))
        claimed = dict(deferred, enforced=True)
        self.assertTrue(any("deferred and `enforced: true`" in e
                            for e in self.errors(role="afs-migrator", rules=[self.rule(), claimed])))

    def test_blocked_handoff_and_unplanned_tickets_are_not_checked(self):
        self.assertEqual(self.errors(verdict="blocked"), [])
        self.assertEqual(self.errors(handoff=".migration/handoffs/BK-05F.md"), [])
        self.assertEqual(self.errors(ticket="HR-04A"), [])


class LedgerRulesTest(unittest.TestCase):
    """Phase 3e: the Migrator records business rules in the ledger; the Verifier covers each (eval v3i, BK-05F)."""

    def setUp(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "tools"))
        import validate
        self.validate = validate
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name)
        self.mig = self.repo / ".migration"
        for d in ("plan", "returns", "ledger"):
            (self.mig / d).mkdir(parents=True)
        (self.mig / "plan/booking.tickets.yaml").write_text(
            "slice: booking\ntickets:\n  - id: BK-05F\n    capabilities: [booking.routing-assign, booking.screen-route]\n")
        t = self.repo / "tests/booking/test_routing.py"
        t.parent.mkdir(parents=True)
        t.write_text("def test_assign_route_rejects_out_of_spec_itinerary():\n    pass\n")

    def tearDown(self):
        self.tmp.cleanup()

    def ledger(self, cap, **extra):
        import yaml
        (self.mig / "ledger" / f"{cap}.yaml").write_text(yaml.safe_dump({"id": cap, **extra}))

    def run_check(self, fn, **doc):
        errs = []
        getattr(self.validate, fn)(self.mig, self.mig / "returns/BK-05F.x.yaml", doc, errs)
        return errs

    def test_the_migrator_records_rules_or_says_why_not(self):
        self.ledger("booking.routing-assign")
        self.ledger("booking.screen-route", no_rules="renders the route only")
        errs = self.run_check("check_migrator_ledger_rules", role="afs-migrator", ticket="BK-05F")
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("booking.routing-assign", errs[0])
        self.ledger("booking.routing-assign", rules=[{"id": "satisfies-spec", "rule": "the itinerary satisfies "
                                                      "the route specification"}])
        self.assertEqual(self.run_check("check_migrator_ledger_rules", role="afs-migrator", ticket="BK-05F"), [])
        self.assertEqual(self.run_check("check_migrator_ledger_rules", role="afs-migrator", ticket="BK-05F",
                                        handoff=".migration/handoffs/BK-05F.md"), [])

    def test_the_verifier_covers_every_ledger_rule(self):
        self.ledger("booking.routing-assign", rules=[{"id": "satisfies-spec", "rule": "the itinerary satisfies "
                                                      "the route specification"}])
        self.ledger("booking.screen-route", no_rules="renders the route only")
        test = "tests/booking/test_routing.py::test_assign_route_rejects_out_of_spec_itinerary"
        other = {"capability": "booking.routing-assign", "rule": "unknown tracking ID is refused",
                 "use_case": "CargoRouting.assign_route", "test": test, "enforced": True}
        doc = {"role": "afs-verifier", "ticket": "BK-05F", "verdict": "pass", "findings": [],
               "rules": [other], "no_rules": {"booking.screen-route": "renders only"}}
        errs = self.run_check("check_verifier_rules", **doc)
        self.assertTrue(any("satisfies-spec" in e for e in errs), errs)
        covered = dict(other, rule="the itinerary satisfies the route specification", enforced=False,
                       ledger_rule="satisfies-spec")
        doc.update(verdict="changes-required", rules=[other, covered],
                   findings=[{"severity": "major", "where": "views.py:36", "what": "spec checked in the view",
                              "evidence": test}])
        self.assertEqual(self.run_check("check_verifier_rules", **doc), [])

    def test_interface_rules_are_the_specs_to_prove_not_a_use_case_test(self):
        # LI-03 (synthetic #232): the About page's rules are facts of its HTTP interface, with no use case behind
        # them; its spec cases prove them, so the Migrator's return asks no use-case test for them (ADR-0092)
        http = [{"id": "trailing-slash", "rule": "/about/ answers like /about", "kind": "interface"},
                {"id": "options", "rule": "OPTIONS describes the resource", "kind": "interface"}]
        self.ledger("booking.screen-route", rules=http)
        self.ledger("booking.routing-assign", rules=[{"id": "satisfies-spec", "rule": "x"}])
        test = "tests/booking/test_routing.py::test_assign_route_rejects_out_of_spec_itinerary"
        proved = {"capability": "booking.routing-assign", "rule": "x", "use_case": "CargoRouting.assign_route",
                  "test": test, "enforced": True, "ledger_rule": "satisfies-spec"}
        doc = {"role": "afs-migrator", "ticket": "BK-05F", "rules": [proved], "no_rules": {}}
        self.assertEqual(self.run_check("check_verifier_rules", **doc), [],
                         "a capability whose rules are all interface rules is covered by its spec")
        self.ledger("booking.screen-route", rules=http + [{"id": "only-open-routes", "rule": "closed routes refused"}])
        errs = "\n".join(self.run_check("check_verifier_rules", **doc))
        self.assertIn("rule 'only-open-routes'", errs, "a business rule beside them still needs its use-case test")
        self.assertNotIn("'trailing-slash'", errs)
        self.assertNotIn("'options'", errs)

    def test_the_ledger_schema_takes_rules(self):
        import json

        from jsonschema import Draft202012Validator
        schema = json.loads((ROOT / "schemas/ledger-entry.schema.json").read_text())
        props = Draft202012Validator(schema["properties"]["rules"])
        props.validate([{"id": "satisfies-spec", "rule": "x", "source": "plan"}])
        props.validate([{"id": "head", "rule": "x", "kind": "interface"}, {"id": "cap", "rule": "y", "kind": "business"}])
        self.assertFalse(props.is_valid([{"id": "Bad Id", "rule": "x"}]))
        self.assertFalse(props.is_valid([{"id": "head", "rule": "x", "kind": "http"}]))


class AcceptanceBlockTest(unittest.TestCase):
    """ADR-0059: the fold eval's folded acceptances that put the fields where the sign-off check can't see them."""

    BLOCK = {"slice": "fees-payments", "tickets": {"total": 5, "merged": 5, "open": 0, "blocked": []},
             "report": ".migration/evidence/fees-payments/report.md", "gates": "all-green", "human_check": "requested"}

    def errors(self, doc):
        out = []
        validate_mod.check_acceptance_block(pathlib.Path("r.yaml"), doc, out)
        return out

    def test_the_block_passes_and_other_roles_and_phases_are_untouched(self):
        self.assertEqual(self.errors({"role": "afs-program-orchestrator", "acceptance": self.BLOCK}), [])
        self.assertEqual(self.errors({"role": "afs-program-orchestrator", "phase": 6}), [])
        self.assertEqual(self.errors({"role": "afs-slice-coordinator", "slice": "x", "human_check": "requested"}), [])

    def test_the_coordinators_layout_and_a_stray_human_check_are_refused(self):
        coord = {"role": "afs-program-orchestrator", "slice": "fees-payments", "human_check": "requested",
                 "acceptance": {"report": "r.md", "gates": "all-green"}}      # fold eval LF r1
        self.assertIn("must be inside the `acceptance` block", self.errors(coord)[0])
        stray = {"role": "afs-program-orchestrator", "acceptance": {k: v for k, v in self.BLOCK.items()
                                                                     if k != "human_check"},
                 "human_check": "requested"}                                   # fold eval LC r2
        found = self.errors(stray)
        self.assertTrue(any("human_check must be inside" in e for e in found), found)
        self.assertTrue(any("needs human_check" in e for e in found), found)


if __name__ == "__main__":
    unittest.main()


class MutationBaseTest(unittest.TestCase):
    """A hardcoded --changed-since defeats CI's $AFS_BASE (eval 4f: pilot Gates mutated the whole codebase)."""

    def errs(self, cmd):
        out = []
        validate_mod.check_mutation_base("profile.yaml", {"gates": {"mutation_changed": [cmd]}}, out)
        return out

    def test_a_hardcoded_base_is_rejected(self):
        self.assertTrue(self.errs("python .migration/harness/tools/afs-mutation --changed-since origin/main"))
        self.assertEqual(self.errs("python .migration/harness/tools/afs-mutation"), [])


class MutationJournalTest(unittest.TestCase):
    def test_journals_from_before_the_base_change_stay_trusted(self):
        new = {"gates": {"mutation_changed": ["python .migration/harness/tools/afs-mutation"]}}
        trusted = validate_mod.gate_commands(new)
        old = validate_mod.cell("python .migration/harness/tools/afs-mutation --changed-since origin/main")
        self.assertIn(old, trusted)
        self.assertIn(validate_mod.cell("python .migration/harness/tools/afs-mutation"), trusted)


class SpecGateTest(unittest.TestCase):
    """ADR-0063: a Migrator ticket that builds a specced capability reports a passing spec gate, backed by the
    journal, with its own capability actually run (not pending)."""

    CMD = "python .migration/harness/tools/afs-spec run"
    HEAD = "# Run journal: FE-01\n\n| UTC | Gate | Exit | Seconds | Command | Log SHA-256 | First highlight | Result |\n"

    def setUp(self):
        import tempfile

        import yaml
        sys.path.insert(0, str(ROOT / "tools"))
        import validate
        self.v = validate
        self.tmp = tempfile.TemporaryDirectory()
        self.mig = pathlib.Path(self.tmp.name) / ".migration"
        for d in ("plan", "returns", "spec/fees", "evidence/runs"):
            (self.mig / d).mkdir(parents=True)
        (self.mig / "plan/fees.tickets.yaml").write_text(
            "slice: fees\ntickets:\n  - id: FE-01\n    capabilities: [fees.calc]\n")
        (self.mig / "spec/fees/late.yaml").write_text(yaml.safe_dump({"capability": "fees.calc", "cases": []}))
        self.profile = {"gates": {"spec": [self.CMD]}}

    def tearDown(self):
        self.tmp.cleanup()

    def journal(self, *rows):
        lines = [f"| 2026-11-22T12:0{i}:00Z | spec-1 | {code} | 3 | `{self.CMD}` | abc | - | {result} |"
                 for i, (code, result) in enumerate(rows)]
        (self.mig / "evidence/runs/FE-01.md").write_text(self.HEAD + "\n".join(lines) + "\n")

    def errs(self, **gates):
        errors = []
        doc = {"role": "afs-migrator", "ticket": "FE-01", "handoff": "none", "gates": gates}
        self.v.check_spec_gate(self.mig, self.mig / "returns/FE-01.afs-migrator.yaml", doc, self.profile, errors)
        return errors

    def test_a_return_committed_before_its_capability_had_a_spec_isnt_held_to_it(self):
        """M7 stand-in #289: BCD-101's first catalog.localdb spec failed the write slice's merged BWC-102 return."""
        import subprocess
        root = self.mig.parent
        spec = self.mig / "spec/fees/late.yaml"
        text = spec.read_text()
        spec.unlink()
        ret = self.mig / "returns/FE-01.afs-migrator.yaml"
        ret.write_text("role: afs-migrator\n")
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=root,
                                        check=True, capture_output=True)
        git("init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "-qm", "the return, no spec yet")
        spec.write_text(text)
        git("add", "-A")
        git("commit", "-qm", "the first spec")
        self.assertEqual(self.errs(), [], "the spec came after the return")
        ret.write_text("role: afs-migrator\nticket: FE-01\n")
        git("add", "-A")
        git("commit", "-qm", "the return again, after the spec")
        self.assertIn("has a customer spec", self.errs()[0])

    def test_ci_defers_the_spec_gate_to_the_prs_gates_job_once_the_capability_is_built(self):
        """M7 stand-in #302: the full spec run didn't fit the session; the PR's own Gates job had passed it."""
        (self.mig / "ledger").mkdir()
        entry = self.mig / "ledger/fees.calc.yaml"
        entry.write_text("id: fees.calc\nstatus: pending\n")
        self.assertIn("isn't marked built in the ledger", self.errs(spec="ci")[0])
        entry.write_text("id: fees.calc\nstatus: migrated\n")
        self.assertEqual(self.errs(spec="ci"), [], "no journal row needed: CI runs the gate")
        self.assertIn("or `gates.spec: ci`", self.errs(spec="skipped")[0])

    def test_a_passing_spec_run_of_the_built_capability_is_accepted(self):
        self.journal(("0", "gate=spec cases=6 failed=0 pending=0"))
        self.assertEqual(self.errs(spec=0), [])

    def test_a_missing_or_failing_gate_is_refused(self):
        self.journal(("1", "gate=spec cases=6 failed=1 pending=0"))
        self.assertIn("needs `gates.spec: 0`", self.errs()[0])
        self.assertIn("the last spec run in", self.errs(spec=0)[0])
        self.journal()
        self.assertIn("has no run of the profile's spec gate", self.errs(spec=0)[0])

    def test_a_run_that_skipped_the_ticket_s_own_capability_doesnt_count(self):
        self.journal(("0", "gate=spec cases=0 failed=0 pending=3 pending_caps=fees.calc"))
        self.assertIn("skipped fees.calc as not built yet", self.errs(spec=0)[0])
        self.journal(("0", "gate=spec cases=3 failed=0 pending=2 pending_caps=loans.list"))
        self.assertEqual(self.errs(spec=0), [])

    def test_no_spec_gate_no_spec_file_or_a_handoff_means_no_check(self):
        self.profile = {"gates": {}}
        self.assertEqual(self.errs(), [])
        self.profile = {"gates": {"spec": [self.CMD]}}
        (self.mig / "spec/fees/late.yaml").unlink()
        self.assertEqual(self.errs(), [])


class LayeringDeclaredTest(unittest.TestCase):
    """Step 4.4 (ADR-0066): a target with code declares its layers as import contracts."""

    def setUp(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "tools"))
        import validate
        self.v = validate
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def errs(self, profile):
        errors = []
        self.v.check_layering_declared(pathlib.Path("profile.yaml"), profile, self.root, errors)
        return errors

    def test_no_code_no_contracts_needed_then_code_needs_them(self):
        (self.root / "src/loans/migrations").mkdir(parents=True)
        (self.root / "src/loans/__init__.py").write_text("")
        (self.root / "src/loans/migrations/0001_initial.py").write_text("x = 1\n")
        self.assertEqual(self.errs({}), [])                     # a package and its migrations aren't code yet
        (self.root / "src/loans/services.py").write_text("def lend():\n    pass\n")
        self.assertIn("e.g. src/loans/services.py) but no `layering.contracts`", self.errs({})[0])
        self.assertEqual(self.errs({"layering": {"contracts": [{"name": "x", "files": ["src/*"], "forbid": ["y"]}]}}), [])

    def test_the_profile_s_target_paths_say_where_code_is(self):
        (self.root / "app").mkdir()
        (self.root / "app/views.py").write_text("x = 1\n")
        self.assertEqual(self.errs({}), [])
        self.assertEqual(len(self.errs({"graph": {"target_paths": ["app", "templates"]}})), 1)


class LedgerRulesAsCommittedTest(unittest.TestCase):
    """A return is checked against the ledger rules as they stood when it was committed (synthetic HM-04)."""

    def test_a_rule_added_later_is_not_a_retroactive_failure(self):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = pathlib.Path(d)
            git = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
            git("init", "-q")
            git("config", "user.email", "t@t")
            git("config", "user.name", "t")
            folder = repo / ".migration"
            (folder / "ledger").mkdir(parents=True)
            (folder / "returns").mkdir()
            entry = folder / "ledger/hold.place.yaml"
            entry.write_text("id: hold.place\nrules:\n- {id: limit, rule: four holds at most}\n")
            ret = folder / "returns/HM-03.afs-migrator.yaml"
            ret.write_text("role: afs-migrator\n")
            git("add", "-A")
            git("commit", "-qm", "build")
            entry.write_text("id: hold.place\nrules:\n- {id: limit, rule: four holds at most}\n"
                             "- {id: first-refusal-wins, rule: the first refusal wins}\n")
            git("add", "-A")
            git("commit", "-qm", "a later rule")
            ids = lambda: [r["id"] for r in validate_mod.ledger_rules_as_of(folder, ret, "hold.place")]
            self.assertEqual(ids(), ["limit"])                      # as HM-03's return was committed
            ret.write_text("role: afs-migrator\nticket: HM-03\n")  # a changed return answers to today's ledger
            self.assertEqual(ids(), ["limit", "first-refusal-wins"])


class EnricherNamesTest(unittest.TestCase):
    """M7: the profile schema took only java-ee and django, so no profile could name a rule pack."""

    def test_rule_packs_and_hand_written_enrichers_pass_and_a_misspelling_fails(self):
        import validate
        errors = []
        validate.check_enrichers("p.yaml", {"graph": {"enrich": {"source": ["aspnet-mvc5", "java-ee"],
                                                                  "target": ["efcore"]}}}, errors)
        self.assertEqual(errors, [])
        validate.check_enrichers("p.yaml", {"graph": {"enrich": {"target": ["azure-function"]}}}, errors)
        self.assertEqual(len(errors), 1)
        self.assertIn("azure-function", errors[0])


class DifferentialTest(unittest.TestCase):
    """M7 stand-in bookcatalog-data: `verification: differential` must cite a passing reconciliation report, on the
    pinned snapshot when there is a pin. CI never has the production data, so the report is the check."""
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

    def errors(self, report=None, pin=None, evidence=None):
        if report is not None:
            p = self.root / ".migration/evidence/data/BCD-102.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("# Data reconciliation\n\n" + report + "\n")
        doc = {"verification": "differential",
               "evidence": evidence if evidence is not None else [".migration/evidence/data/BCD-102.md"]}
        errs = []
        validate_mod.check_differential(self.root, "ledger/catalog.localdb.yaml", doc,
                                    {"data": {"snapshot_pin": pin}} if pin else {}, errs)
        return errs

    def test_differential_needs_a_passing_report_on_the_pinned_snapshot(self):
        ok = "AFS-RESULT gate=data-reconcile tables=1 rows=7 mismatched_tables=0 snapshot=" + "a" * 64
        self.assertEqual(self.errors(ok), [])
        self.assertEqual(self.errors(ok, pin="a" * 64), [])
        self.assertIn("pinned snapshot", self.errors(ok, pin="b" * 64)[0])
        self.assertIn("mismatched_tables=1", self.errors(ok.replace("tables=0", "tables=1"))[0])
        self.assertIn("needs a committed reconciliation report", self.errors(evidence=["tests/T.cs::X"])[0])
        errs = []
        validate_mod.check_differential(self.root, "x", {"verification": "spec-derived"}, {}, errs)
        self.assertEqual(errs, [], "other verifications are not this rule's")
