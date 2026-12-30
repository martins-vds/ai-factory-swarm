"""tools/check_inputs.py: which tokens count as named inputs, and the exit code."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import check_inputs  # noqa: E402

TICKET = ("Inputs: `.migration/graphs/source/full/knowledge-graph.json`, `docs/adr/0001-*.md`.\n"
          "Write `.migration/returns/TC-04.afs-migrator.yaml`; load `afs-ledger`; see `martins-vds/x#3`, "
          "`https://example.org/a`, `<ticket>`, `pytest -q`.\n")


class CheckInputsTest(unittest.TestCase):
    def test_candidates_skip_outputs_skills_refs_urls_placeholders_and_commands(self):
        self.assertEqual(check_inputs.candidates(TICKET),
                         [".migration/graphs/source/full/knowledge-graph.json", "docs/adr/0001-*.md"])

    def test_routes_are_not_repo_paths(self):
        """Synthetic LI-AUDIT2: `/about` and `/about/` in a ticket were reported as missing inputs."""
        self.assertEqual(check_inputs.candidates("routes `/about`, `/about/` and `/ui/about/`; file `src/a.py`"),
                         ["src/a.py"])

    def test_a_file_with_a_line_number_is_the_file(self):
        """M7 adopt#77: `BookMutations.cs:7` refused a dispatch as MISSING though the file existed."""
        self.assertEqual(check_inputs.candidates(
            "`src/A/BookMutations.cs:7`, `src/A/Create.cs:51-55`, `src/A/Edit.cs#L78`, `src/A/Edit.cs#L78-L80`"),
            ["src/A/BookMutations.cs", "src/A/Create.cs", "src/A/Edit.cs"])

    def test_a_media_type_is_not_a_path(self):
        """M7 adopt#89: `application/problem+json` refused a dispatch as MISSING."""
        self.assertEqual(check_inputs.candidates(
            "`application/problem+json`, `text/html`, `application/vnd.api+json`, `text/notes.md`, `src/A.cs`, "
            "`application/Program.cs`, `image/logo.png`"),
            ["text/notes.md", "src/A.cs", "application/Program.cs", "image/logo.png"])

    def test_exit_code_reflects_missing_inputs(self):
        with tempfile.TemporaryDirectory() as t:
            run = lambda: subprocess.run([sys.executable, str(ROOT / "tools/check_inputs.py")], input=TICKET,
                                         cwd=t, capture_output=True, text=True)
            r = run()
            self.assertEqual(r.returncode, 1)
            self.assertIn("MISSING .migration/graphs/source/full/knowledge-graph.json", r.stdout)
            os.makedirs(os.path.join(t, ".migration/graphs/source/full"))
            os.makedirs(os.path.join(t, "docs/adr"))
            pathlib.Path(t, ".migration/graphs/source/full/knowledge-graph.json").write_text("{}")
            pathlib.Path(t, "docs/adr/0001-x.md").write_text("x")
            self.assertEqual(run().returncode, 0)

    def test_a_path_the_text_names_as_gone_is_not_an_input(self):
        """WSL: a probe explaining the skills move was refused as MISSING .github/skills/."""
        text = ("Skills moved from `.github/skills/` to `.agents/skills/`. The `old/thing.md` file was removed. "
                "Deleted `legacy/x.cs` last week. Read `src/A.cs` and `docs/kept.md`.")
        got = check_inputs.candidates(text)
        self.assertNotIn(".github/skills/", got)
        self.assertNotIn("old/thing.md", got)
        self.assertNotIn("legacy/x.cs", got)
        self.assertIn("src/Old.cs", check_inputs.candidates("Replace the old `src/Old.cs` behaviour."),
                      "only an explicit removal skips a path")
        self.assertIn("src/Foo.cs", check_inputs.candidates("Read `src/Foo.cs`, since the old helper was removed."),
                      "WSL on #514: another noun's removal doesn't exempt the path")
        self.assertIn("src/Foo.cs", check_inputs.candidates("Since we removed the cache, read `src/Foo.cs`."),
                      "nor before it")
        self.assertNotIn("a/b.md", check_inputs.candidates("`a/b.md` (removed) and `c/d.md` has been deleted."))
        self.assertNotIn("c/d.md", check_inputs.candidates("`a/b.md` (removed) and `c/d.md` has been deleted."))
        self.assertEqual([p for p in got if p in ("src/A.cs", "docs/kept.md", ".agents/skills/")],
                         [".agents/skills/", "src/A.cs", "docs/kept.md"], "the rest are still inputs")

    def test_a_path_in_the_tickets_write_scope_is_one_to_create(self):
        """M7 stand-in #275: the Characterizer's own output folder, named in its plan files, refused its dispatch."""
        ticket = ("Write the spec under `.migration/spec/bookcatalog-data/`; read `src/A.cs`; also `docs/x.md`.\n\n"
                  "## Scope\nAFS-SCOPE: .migration/spec/bookcatalog-data/\nAFS-SCOPE: `database/migrations/*.sql`\n")
        self.assertEqual(check_inputs.write_scope(ticket), [".migration/spec/bookcatalog-data", "database/migrations/*.sql"])
        with tempfile.TemporaryDirectory() as t:
            pathlib.Path(t, "src").mkdir()
            pathlib.Path(t, "src/A.cs").write_text("x")
            r = subprocess.run([sys.executable, str(ROOT / "tools/check_inputs.py")], input=ticket, cwd=t,
                               capture_output=True, text=True)
            self.assertIn("create  .migration/spec/bookcatalog-data/", r.stdout)
            self.assertIn("MISSING docs/x.md", r.stdout, "a path outside the scope is still an input")
            self.assertEqual(r.returncode, 1)
            pathlib.Path(t, "docs").mkdir()
            pathlib.Path(t, "docs/x.md").write_text("x")
            self.assertEqual(subprocess.run([sys.executable, str(ROOT / "tools/check_inputs.py")], input=ticket,
                                            cwd=t, capture_output=True, text=True).returncode, 0)

    def test_a_planner_tickets_files_list_is_its_write_scope(self):
        """WSL on #497: stand-in #275's real body lists its scope under `- **Files**`, with no AFS-SCOPE line."""
        body = ("## Acceptance criteria\n\n- [ ] `.migration/spec/bookcatalog-data/` contains runnable cases.\n"
                "- [ ] `afs-spec check --require` passes; update `.migration/ledger/catalog.localdb.yaml`.\n\n"
                "## Blocked by\n\nNone.\n\n- **Files**\n  - `.migration/spec/bookcatalog-data/`\n"
                "  - `.migration/evidence/bookcatalog-data/characterization.md`\n"
                "  - `.migration/ledger/catalog.localdb.yaml`\n\n## Ledger entries touched\n\n- `catalog.localdb`")
        self.assertEqual(check_inputs.write_scope(body),
                         [".migration/spec/bookcatalog-data", ".migration/evidence/bookcatalog-data/characterization.md",
                          ".migration/ledger/catalog.localdb.yaml"])
        with tempfile.TemporaryDirectory() as t:
            r = subprocess.run([sys.executable, str(ROOT / "tools/check_inputs.py")], input=body, cwd=t,
                               capture_output=True, text=True)
            self.assertIn("create  .migration/spec/bookcatalog-data/", r.stdout)

    def test_a_named_prefix_matches_an_existing_file(self):
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "docs/adr"))
            pathlib.Path(t, "docs/adr/0001-ddd-layers.md").write_text("x")
            cwd = os.getcwd()
            os.chdir(t)
            try:
                self.assertTrue(check_inputs.exists("docs/adr/0001"))
                self.assertFalse(check_inputs.exists("docs/adr/0004"))
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()


class NotEveryPathIsAFile(unittest.TestCase):
    """M7: three Characterizer continuations stopped in a row on tokens that weren't missing files."""

    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        g = lambda *a: subprocess.run(["git", *a], cwd=self.d, check=True, capture_output=True)
        g("init", "-q", "-b", "main")
        g("config", "user.email", "t@e"); g("config", "user.name", "t")
        (self.d / ".github/skills/afs-migration-contract/references").mkdir(parents=True)
        (self.d / ".github/skills/afs-migration-contract/references/spec.md").write_text("x")
        (self.d / ".migration/handoffs").mkdir(parents=True)
        (self.d / ".migration/handoffs/97.md").write_text("x")
        g("add", "."); g("commit", "-qm", "base")
        g("branch", "copilot/write-spec")

    def run_check(self, text, *args):
        return subprocess.run([sys.executable, str(ROOT / "tools/check_inputs.py"), "--text", text, *args],
                              cwd=self.d, capture_output=True, text=True)

    def test_a_branch_and_a_skill_relative_doc_are_found(self):
        r = self.run_check("Base `copilot/write-spec`; read `references/spec.md`.")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("(branch copilot/write-spec)", r.stdout)
        self.assertIn("(.github/skills/afs-migration-contract/references/spec.md)", r.stdout)

    def test_a_named_handoff_is_an_input_and_ref_checks_that_commits_tree(self):
        self.assertEqual(self.run_check("Continue from `.migration/handoffs/97.md`.", "--ref", "main").returncode, 0)
        r = self.run_check("Continue from `.migration/handoffs/101.md`.", "--ref", "main")
        self.assertEqual(r.returncode, 1)
        self.assertIn("MISSING .migration/handoffs/101.md", r.stdout)
