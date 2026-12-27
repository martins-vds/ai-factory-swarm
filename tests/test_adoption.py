"""ADR-0112: adopting a migration the harness did not start."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import adoption  # noqa: E402

FUNCTIONS = '''using Microsoft.Azure.Functions.Worker;
public class BooksFunctions {
    [Function("GetBooks")]
    public object GetBooks([HttpTrigger(AuthorizationLevel.Function, "get", Route = "books")] object req) => null;
    [Function("CreateBook")]
    public object Create([HttpTrigger(AuthorizationLevel.Function, "post", Route = "books")] object req) => null;
}
'''


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class AdoptedTarget(unittest.TestCase):
    """A target a manual migration filled: code, a test, an EF migration, committed."""

    def setUp(self):
        if not adoption.cs_parser_available():     # WSL on #428: skip, don't fail, where tree-sitter isn't installed
            self.skipTest("tree-sitter-c-sharp isn't installed (the harness's pinned Python has it)")
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)
        files = {
            "src/App/App.csproj": "<Project/>",
            "src/App/BooksFunctions.cs": FUNCTIONS,
            "src/App/Data/Migrations/20240101_Init.cs": "// migration",
            "tests/App.Tests/BooksTests.cs": "// test",
            ".migration/profile.yaml": yaml.safe_dump({"graph": {"enrich": {"target": ["azure-functions"]}}}),
        }
        for rel, text in files.items():
            (self.d / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.d / rel).write_text(text)
        (self.d / ".migration/harness/tools").mkdir(parents=True)
        git(self.d, "init", "-q")
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "manual migration")
        self.cwd = os.getcwd()
        os.chdir(self.d)
        self.addCleanup(os.chdir, self.cwd)

    def adopt(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-adopt"), "inventory", *args], cwd=self.d,
                              capture_output=True, text=True)


class InventoryTest(AdoptedTarget):
    def test_the_baseline_records_code_read_entry_points_files_data_and_tests(self):
        r = self.adopt()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = adoption.load()
        self.assertEqual(doc["adopted_at"], git(self.d, "rev-parse", "HEAD"))
        self.assertEqual(sorted((e["verb"], e["route"]) for e in doc["entry_points"]),
                         [("GET", "/api/books"), ("POST", "/api/books")])
        self.assertTrue(all(e["file"] == "src/App/BooksFunctions.cs" for e in doc["entry_points"]))
        paths = {f["path"] for f in doc["files"]}
        self.assertIn("src/App/BooksFunctions.cs", paths)
        self.assertFalse(any(p.startswith(".migration/") for p in paths), "harness state isn't target code")
        self.assertEqual(doc["data"]["files"], ["src/App/Data/Migrations/20240101_Init.cs"])
        self.assertEqual(doc["tests"], ["tests/App.Tests/BooksTests.cs"])

    def test_it_is_written_once_and_only_from_a_commit(self):
        self.assertEqual(self.adopt().returncode, 0)
        again = self.adopt()
        self.assertEqual(again.returncode, 1)
        self.assertIn("written once", again.stderr)
        adoption.ADOPTION.unlink()
        (self.d / "src/App/BooksFunctions.cs").write_text(FUNCTIONS + "// edited\n")
        dirty = self.adopt()
        self.assertEqual(dirty.returncode, 1)
        self.assertIn("uncommitted", dirty.stderr)


class MutationExemptTest(AdoptedTarget):
    def test_unchanged_unclaimed_files_are_exempt_and_a_change_or_a_ticket_brings_them_in(self):
        self.assertEqual(self.adopt().returncode, 0)
        doc = adoption.load()
        code = "src/App/BooksFunctions.cs"
        self.assertIn(code, adoption.mutation_exempt(doc, claimed=set()))
        self.assertNotIn(code, adoption.mutation_exempt(doc, claimed={code}), "a ticket claims it")
        (self.d / code).write_text(FUNCTIONS + "// fixed\n")
        git(self.d, "commit", "-qam", "touch")
        self.assertNotIn(code, adoption.mutation_exempt(doc, claimed=set()), "changed since adoption")

    def test_a_folder_or_glob_in_a_ticket_claims_the_files_under_it(self):
        """WSL review of #421: the stand-in's tickets name folders (`src/BookCatalog.Functions/`)."""
        self.assertEqual(self.adopt().returncode, 0)
        doc = adoption.load()
        code = "src/App/BooksFunctions.cs"
        for claim in ({"src/App/"}, {"src/App"}, {"src/**/*.cs"}, {"src/*/BooksFunctions.cs"}):
            self.assertNotIn(code, adoption.mutation_exempt(doc, claimed=claim), claim)
        self.assertIn(code, adoption.mutation_exempt(doc, claimed={"src/Ap"}), "a prefix that isn't a folder")

    def test_claimed_files_come_from_plan_tickets(self):
        plan = self.d / ".migration/plan"
        plan.mkdir(parents=True)
        (plan / "books.tickets.yaml").write_text(yaml.safe_dump(
            {"slice": "books", "tickets": [{"id": "B-1", "files": ["src/App/BooksFunctions.cs"]}]}))
        self.assertEqual(adoption.claimed_files(str(plan)), {"src/App/BooksFunctions.cs"})


class GateTest(AdoptedTarget):
    def test_an_adopted_unowned_entry_point_warns_and_another_still_fails(self):
        self.assertEqual(self.adopt().returncode, 0)
        doc = adoption.load()
        f = "src/App/BooksFunctions.cs"
        self.assertTrue(adoption.is_adopted_entry({"type": "endpoint", "name": "GET /api/books", "filePath": f}, doc))
        self.assertTrue(adoption.is_adopted_entry({"type": "endpoint", "name": "GET api/books", "filePath": f}, doc),
                        "matched on verb, route and file, whatever the spelling")
        self.assertFalse(adoption.is_adopted_entry({"type": "endpoint", "name": "DELETE /api/books", "filePath": f},
                                                   doc))
        self.assertFalse(adoption.is_adopted_entry({"type": "endpoint", "name": "GET /api/books",
                                                    "filePath": "src/Other.cs"}, doc))
        # the gate itself: a graph with the two adopted endpoints and one new one, no slice owning any
        graph = {"nodes": [
            {"id": "a", "type": "endpoint", "name": "GET /api/books", "filePath": f},
            {"id": "b", "type": "endpoint", "name": "POST /api/books", "filePath": f},
            {"id": "c", "type": "endpoint", "name": "DELETE /api/books", "filePath": f}], "edges": []}
        g = self.d / ".migration/graphs/target/full"
        g.mkdir(parents=True)
        (g / "knowledge-graph.json").write_text(json.dumps(graph))
        (self.d / ".migration/source.lock").write_text("repo: o/s\nsha: " + "0" * 40 + "\n")
        r = subprocess.run([sys.executable, str(ROOT / "tools/graph_gate.py"), "--side", "target",
                            "--enforce-ownership"], cwd=self.d, capture_output=True, text=True)
        out = r.stdout + r.stderr
        self.assertIn("2 adopted, unverified", out)
        self.assertIn("endpoint=DELETE /api/books", out)
        self.assertNotIn("endpoint=GET /api/books (src/App/BooksFunctions.cs) is owned by no slice", out)
        self.assertEqual(r.returncode, 1, "the new endpoint still fails ownership")


class BootstrapTest(unittest.TestCase):
    def test_the_baseline_is_listed_in_installed_json_so_an_edit_fails(self):
        import bootstrap
        import check_installed
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        (d / ".migration").mkdir()
        (d / ".migration/adoption.yaml").write_text("adopted_at: abc\n")
        (d / ".migration/harness/tools").mkdir(parents=True)
        (d / ".migration/harness/schemas").mkdir(parents=True)
        (d / ".migration/harness/legacy-returns.json").write_text("{}")
        (d / ".migration/harness/session-setup.json").write_text("{}")
        (d / ".github/agents").mkdir(parents=True)
        (d / ".github/hooks").mkdir(parents=True)
        for h in ("rtk-rewrite.json", "afs-cost.json", "afs-finish.json"):
            (d / ".github/hooks" / h).write_text("{}")
        bootstrap.write_manifest(d, "0.0.0", "a" * 40, [])
        manifest = json.loads((d / ".migration/harness/installed.json").read_text())
        self.assertIn(".migration/adoption.yaml", [e["path"] for e in manifest["entries"]])
        self.assertEqual(check_installed.check(d)[1], [])
        (d / ".migration/adoption.yaml").write_text("adopted_at: widened\n")
        self.assertIn("edited: .migration/adoption.yaml", check_installed.check(d)[1])


class BootstrapAdoptTest(AdoptedTarget):
    def test_bootstrap_adopt_records_the_baseline_once(self):
        import bootstrap
        profile = yaml.safe_load((self.d / ".migration/profile.yaml").read_text())
        note = bootstrap.adopt_baseline(self.d, profile, "h" * 40)
        self.assertIn("2 entry point(s) from 1 rule pack(s)", note)
        self.assertEqual(adoption.load()["harness_commit"], "h" * 40)
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.adopt_baseline(self.d, profile, "h" * 40)


class StatusTest(AdoptedTarget):
    def status(self):
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-adopt"), "status"], cwd=self.d,
                              capture_output=True, text=True).stdout

    def test_ownership_is_exact_and_done_needs_every_file_claimed_or_ruled(self):
        self.assertEqual(self.adopt().returncode, 0)
        slices = self.d / ".migration/slices"
        slices.mkdir(parents=True)
        # WSL review of #421: `/api/books/{id}` must not make `GET /api/books` owned
        (slices / "books.yaml").write_text(yaml.safe_dump({"entry_points": {"target": ["endpoint=GET /api/books/{id}"]}}))
        out = self.status()
        self.assertIn("unowned_entry_points=2", out)
        (slices / "books.yaml").write_text(yaml.safe_dump({"entry_points": {"target": [
            "endpoint=GET /api/books", "endpoint=POST /api/books"]}}))
        out = self.status()
        self.assertIn("unowned_entry_points=0", out)
        self.assertIn("done=no", out, "files no ticket claims are still unmeasured")
        doc = adoption.load()
        rulings = {"files": [{"path": f["path"], "ruling": "o/r#9", "reason": "startup glue"} for f in doc["files"]]}
        (self.d / ".migration/adoption-rulings.yaml").write_text(yaml.safe_dump(rulings))
        out = self.status()
        self.assertIn("done=yes", out)

    def test_only_head_is_inventoried(self):
        with self.assertRaises(ValueError):
            adoption.inventory(self.d, "HEAD~1")


class FollowupTest(AdoptedTarget):
    def status(self, env=None):
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-adopt"), "status"], cwd=self.d,
                              capture_output=True, text=True, env=env)

    def test_an_entry_point_removed_on_purpose_can_be_ruled_out(self):
        """WSL, #421 follow-up: nothing could clear an adopted endpoint a slice removed deliberately."""
        self.assertEqual(self.adopt().returncode, 0)
        doc = adoption.load()
        eps = [dict(verb=e.get("verb") or "", route=e["route"], file=e["file"]) for e in doc["entry_points"]]
        rulings = {"entry_points": [dict(eps[0], ruling="o/r#7", reason="the legacy app never had it")],
                   "files": [{"path": f["path"], "ruling": "o/r#9", "reason": "glue"} for f in doc["files"]]}
        (self.d / ".migration/adoption-rulings.yaml").write_text(yaml.safe_dump(rulings))
        out = self.status().stdout
        self.assertIn(f"unowned_entry_points={len(eps) - 1}", out)
        rulings["entry_points"] = [dict(e, ruling="o/r#7", reason="removed") for e in eps]
        rulings["entry_points"].append(dict(eps[0], route="/api/nope", ruling="bad", reason="ignored"))
        (self.d / ".migration/adoption-rulings.yaml").write_text(yaml.safe_dump(rulings))
        self.assertIn("done=yes", self.status().stdout)

    def test_a_graph_dir_override_with_no_graph_falls_back_instead_of_crashing(self):
        """WSL, #421 follow-up: AFS_GRAPH_TARGET_DIR pointing at an empty folder made `None[:2]` raise."""
        self.assertEqual(self.adopt().returncode, 0)
        (self.d / ".migration/graphs/target/full").mkdir(parents=True, exist_ok=True)
        (self.d / ".migration/graphs/target/full/knowledge-graph.json").write_text('{"nodes": [], "edges": []}')
        empty = self.d / "empty"
        empty.mkdir()
        r = self.status(env=dict(os.environ, AFS_GRAPH_TARGET_DIR=str(empty)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("AFS-RESULT gate=adoption", r.stdout)


ENTITY = """using System.ComponentModel.DataAnnotations;
namespace App;
public sealed class Book
{
    public int Id { get; set; }
    [Required]
    [StringLength(200)]
    public string Title { get; set; } = null!;
    public DateTime CreatedDate { get; set; }
}
"""
CONTEXT = """using Microsoft.EntityFrameworkCore;
namespace App;
public class CatalogContext : DbContext
{
    public DbSet<Book> Books { get; set; } = null!;
}
"""


class SchemaTest(AdoptedTarget):
    """WSL on adopt#25: the app created its schema at runtime (a DbContext and an entity, no migrations), so
    `data.files` was empty and the Migrator had nothing to check the ported schema against."""

    def setUp(self):
        super().setUp()
        (self.d / "src/App/Data/Migrations/20240101_Init.cs").unlink()
        (self.d / "src/App/Book.cs").write_text(ENTITY)
        (self.d / "src/App/CatalogContext.cs").write_text(CONTEXT)
        (self.d / ".migration/profile.yaml").write_text(
            yaml.safe_dump({"graph": {"enrich": {"target": ["azure-functions", "efcore"]}}}))
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "runtime schema")

    def test_the_entity_and_context_are_inventoried_and_their_columns_printed(self):
        self.assertEqual(self.adopt().returncode, 0, self.adopt().stderr)
        doc = adoption.load()
        self.assertEqual(doc["data"]["tables"], ["Book"])
        self.assertEqual(doc["data"]["files"], ["src/App/Book.cs", "src/App/CatalogContext.cs"])
        s = adoption.schema(".", None, doc)
        self.assertEqual(s["tables"][0]["columns_from"], "src/App/Book.cs")
        self.assertEqual(s["rev"], doc["adopted_at"])
        cols = {c["name"]: c for c in s["tables"][0]["columns"]}
        self.assertEqual(list(cols), ["Id", "Title", "CreatedDate"])
        self.assertEqual(cols["Title"]["attributes"], ["[Required]", "[StringLength(200)]"])
        self.assertEqual(cols["CreatedDate"]["type"], "DateTime")

    def test_a_baseline_with_empty_data_files_still_finds_the_schema(self):
        """WSL on #428: adopt's baseline (written before this fix) has `data.files: []`; the schema is found from
        the adoption commit by its tables alone."""
        self.assertEqual(self.adopt().returncode, 0)
        doc = adoption.load()
        doc["data"]["files"] = []
        t = adoption.schema(".", None, doc)["tables"][0]
        self.assertEqual([f["path"] for f in t["files"]], ["src/App/Book.cs", "src/App/CatalogContext.cs"])
        self.assertTrue(all(f["blob"] for f in t["files"]))
        self.assertEqual([c["name"] for c in t["columns"]], ["Id", "Title", "CreatedDate"])

    def test_a_test_stand_in_declaring_the_entity_is_not_a_schema_file(self):
        """WSL on #428: `class Book` in a test project isn't the schema."""
        (self.d / "tests/App.Tests/Book.cs").write_text(ENTITY.replace("namespace App;", "namespace App.Tests;"))
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "test stand-in")
        self.assertEqual(adoption.schema_files(self.d, "HEAD", ["Book"]),
                         {"Book": ["src/App/Book.cs", "src/App/CatalogContext.cs"]})

    def test_changes_since_adoption_are_listed(self):
        self.assertEqual(self.adopt().returncode, 0)
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "setup")
        doc = adoption.load()
        (self.d / "src/App/Book.cs").write_text(ENTITY.replace("200", "100").replace(
            "    public DateTime CreatedDate { get; set; }\n", "    public bool IsActive { get; set; }\n"))
        git(self.d, "commit", "-qam", "port")
        changes = adoption.schema_changes(adoption.schema(".", None, doc), adoption.schema(".", "HEAD", doc))
        self.assertEqual(changes, ["Book.CreatedDate: removed", "Book.IsActive: added (bool)",
                                   "Book.Title: string ['[Required]', '[StringLength(200)]'] -> "
                                   "string ['[Required]', '[StringLength(100)]']"])
        out = subprocess.run([sys.executable, str(ROOT / "tools/afs-adopt"), "schema", "--against", "HEAD"],
                             cwd=self.d, capture_output=True, text=True).stdout
        self.assertIn("AFS-RESULT gate=adoption-schema tables=1 changes=3", out)
