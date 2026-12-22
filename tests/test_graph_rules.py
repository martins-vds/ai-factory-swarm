"""tools/graph_rules.py: rule packs, framework links as tree-sitter queries plus what each match adds (ADR-0101)."""
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import enrich_graph  # noqa: E402
import graph_rules  # noqa: E402

FIX = ROOT / "tests/fixtures/graph_rules"
PACK = FIX / "mini-mvc.yaml"
CTRL = "src/Shop/Controllers/OrdersController.cs"


def edges(g, etype):
    return sorted((e["source"], e["target"]) for e in g.doc["edges"] if e["type"] == etype)


class RulePackTest(unittest.TestCase):
    def run_pack(self, doc=None, pack=PACK):
        g = enrich_graph.Graph(doc or {"nodes": [], "edges": []})
        unresolved = graph_rules.enrich(g, FIX / "csharp", pack)
        return g, unresolved

    def test_tables_reads_writes_endpoints_and_pages_from_a_generic_mvc_fixture(self):
        g, unresolved = self.run_pack()
        tables = sorted(n["name"] for n in g.nodes.values() if n["type"] == "table")
        self.assertEqual(tables, ["Customer", "Order"])
        order = "table:src/Shop/Data/ShopContext.cs:Order"
        self.assertEqual(edges(g, "reads_from"), [(f"method:{CTRL}:OrdersController.Index", order)])
        self.assertEqual(edges(g, "writes_to"), [(f"method:{CTRL}:OrdersController.Create", order)],
                         "the Remove in a comment is no write")
        endpoints = sorted(n["name"] for n in g.nodes.values() if n["type"] == "endpoint")
        self.assertEqual(endpoints, ["GET /Orders/Audit", "GET /Orders/Index", "POST /Orders/Create"])
        self.assertIn((f"method:{CTRL}:OrdersController.Index", "page:src/Shop/Views/Orders/Index.cshtml"),
                      edges(g, "routes"))
        self.assertEqual(unresolved, 2, "Audit's view file doesn't exist: its page and edge are skipped, never guessed")
        self.assertFalse(any("Ignored" in n["id"] for n in g.nodes.values()), "obj/ is skipped")
        tags = {e["description"] for e in g.doc["edges"]}
        self.assertIn("afs-enriched:mini-mvc/ef-read", tags)

    def test_the_graphs_own_method_node_is_reused(self):
        own = {"id": "function:index", "type": "method", "name": "OrdersController.Index", "filePath": CTRL,
               "lineRange": [11, 15]}
        g, _ = self.run_pack({"nodes": [own], "edges": []})
        self.assertIn(("function:index", "table:src/Shop/Data/ShopContext.cs:Order"), edges(g, "reads_from"))

    def test_an_undefined_lookup_is_skipped_and_counted(self):
        with tempfile.TemporaryDirectory() as d:
            doc = graph_rules.yaml.safe_load(PACK.read_text())
            doc["rules"] = [r for r in doc["rules"] if r["id"] != "ef-dbset-table"]
            pack = pathlib.Path(d, "p.yaml")
            pack.write_text(graph_rules.yaml.safe_dump(doc))
            g, unresolved = self.run_pack(pack=pack)
        self.assertEqual(edges(g, "reads_from"), [])
        self.assertEqual(unresolved, 4, "a read and a write without their table, and the missing view's two steps")

    def test_a_bad_pack_or_query_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            bad = pathlib.Path(d, "bad.yaml")
            bad.write_text("enricher: x\nlanguage: c_sharp\nrules: [{id: r, query: '(nope', emit: [{node: {type: t}}]}]\n")
            with self.assertRaisesRegex(graph_rules.RulePackError, "bad query"):
                self.run_pack(pack=bad)
            bad.write_text("enricher: x\nlanguage: c_sharp\nrules: [{id: r, query: '(identifier)', emit: [{oops: {}}]}]\n")
            with self.assertRaisesRegex(graph_rules.RulePackError, "node, edge, define"):
                self.run_pack(pack=bad)
            bad.write_text("enricher: x\nlanguage: cobol\nrules: [{id: r, query: '(x)', emit: [{node: {type: t}}]}]\n")
            with self.assertRaisesRegex(graph_rules.RulePackError, "tree_sitter_cobol"):
                self.run_pack(pack=bad)

    def test_filters(self):
        m = graph_rules.Match(graph_rules.Engine(None, FIX, {}), "r", "a.cs", FIX / "a.cs", {})
        self.assertEqual(m.fill("{x|default:GET}"), "GET")
        self.assertEqual(m.fill("{x|strip_prefix:Http|upper|default:GET}"), "GET")
        with self.assertRaises(graph_rules.Unresolved):
            m.fill("{x|upper}")
        self.assertEqual(m.fill("{file}"), "a.cs")

    def test_enrich_graph_runs_a_pack_by_name_or_file(self):
        with tempfile.TemporaryDirectory() as d:
            graph = pathlib.Path(d, "kg.json")
            graph.write_text(json.dumps({"project": {}, "nodes": [], "edges": []}))
            r = subprocess.run([sys.executable, str(ROOT / "tools/enrich_graph.py"), str(graph), "--root",
                                str(FIX / "csharp"), "--rules", str(PACK)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("mini-mvc (rule pack): +", r.stdout)
            self.assertIn("2 unresolved", r.stdout)
            doc = json.loads(graph.read_text())
            self.assertEqual(doc["project"]["afsEnrichment"]["enrichers"], ["mini-mvc"])
            tools = pathlib.Path(d, "tools")
            shutil.copytree(ROOT / "tools", tools, ignore=shutil.ignore_patterns("__pycache__"))
            (tools / "rules").mkdir(exist_ok=True)
            shutil.copy(PACK, tools / "rules/mini-mvc.yaml")
            r = subprocess.run([sys.executable, str(tools / "enrich_graph.py"), str(graph), "--root",
                                str(FIX / "csharp"), "--enricher", "mini-mvc"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = subprocess.run([sys.executable, str(tools / "enrich_graph.py"), str(graph), "--root",
                                str(FIX / "csharp"), "--enricher", "nope"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("no hand-written enricher or rule pack", r.stderr)


class TryPackTest(unittest.TestCase):
    def test_the_cli_tries_a_pack_and_reports_per_rule(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools/graph_rules.py"), str(PACK), "--root",
                            str(FIX / "csharp")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("mini-mvc/ef-dbset-table: 2", r.stdout)
        self.assertIn("AFS-RESULT gate=graph-rules pack=mini-mvc unresolved=2", r.stdout)


if __name__ == "__main__":
    unittest.main()
