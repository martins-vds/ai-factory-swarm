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
        unresolved, _ = graph_rules.enrich(g, FIX / "csharp", pack)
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
        self.assertIn("AFS-RESULT gate=graph-rules pack=mini-mvc unresolved=2 pending=0 provisional_edges=0", r.stdout)


class AskRuleTest(unittest.TestCase):
    """ADR-0102: ask once, record, replay, confirm."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        shutil.copytree(FIX / "csharp", self.tmp / "app")
        (self.tmp / "app/src/Shop/Controllers/LegacyController.cs").write_text(
            "using System.Web.Mvc;\nnamespace Shop.Controllers {\n  public class LegacyController : Controller {\n"
            "    [CustomRoute(\"orders/archive\")]\n    public object Archive() { return Archiver.Run(); }\n  }\n}\n")
        doc = graph_rules.yaml.safe_load(PACK.read_text())
        doc["rules"].append({"id": "custom-route", "query": (
            "(method_declaration (attribute_list (attribute name: (identifier) @a (#eq? @a \"CustomRoute\")))) "
            "@construct"), "ask": {"question": "Which HTTP endpoint does this method serve?"}})
        self.pack = self.tmp / "pack.yaml"
        self.pack.write_text(graph_rules.yaml.safe_dump(doc))
        self.res = self.tmp / "resolutions.yaml"

    def build(self):
        g = enrich_graph.Graph({"nodes": [], "edges": []})
        unresolved, pending = graph_rules.enrich(g, self.tmp / "app", self.pack, self.res)
        return g, pending

    def answer(self, reply):
        return lambda prompt, model=None: (reply, "test-model")

    def test_a_pending_construct_is_asked_once_recorded_and_replayed_as_provisional(self):
        g, pending = self.build()
        self.assertEqual([p["key"] for p in pending],
                         ["mini-mvc/custom-route@src/Shop/Controllers/LegacyController.cs:4"])
        records = {}
        seen = []

        def asker(prompt, model=None):
            seen.append(prompt)
            return ('Looked it up. {"kind": "endpoint", "route": "/orders/archive", "http_method": "post", '
                    '"reads": ["Order", "Ghost"], "writes": [], "sources": ["https://example.org/docs"], '
                    '"confidence": 0.7}', "test-model")
        self.assertEqual(graph_rules.ask_pending(pending, records, asker), [])
        self.assertIn("CustomRoute", seen[0])
        self.assertIn('"confidence"', seen[0], "the schema is in the question")
        graph_rules.save_resolutions(self.res, records)
        g, pending = self.build()
        self.assertEqual(pending, [], "replayed, not asked again")
        ep = next(n for n in g.nodes.values() if n["type"] == "endpoint" and n["name"] == "POST /orders/archive")
        self.assertTrue(ep["provisional"])
        legacy = [e for e in g.doc["edges"] if "custom-route" in e["description"]]
        self.assertEqual(sorted(e["type"] for e in legacy), ["reads_from", "routes"], "Ghost isn't invented")
        self.assertTrue(all(e["provisional"] for e in legacy))
        rec = graph_rules.load_resolutions(self.res)["mini-mvc/custom-route@src/Shop/Controllers/LegacyController.cs:4"]
        self.assertEqual((rec["model"], rec["sources"], rec["confirmed_by"]),
                         ("test-model", ["https://example.org/docs"], None))

    def test_a_confirmed_resolution_is_not_provisional_and_changed_code_is_asked_again(self):
        g, pending = self.build()
        records = {}
        graph_rules.ask_pending(pending, records, self.answer(
            '{"kind": "endpoint", "route": "/orders/archive", "http_method": "GET", "sources": [], "confidence": 1}'))
        key = pending[0]["key"]
        records[key]["confirmed_by"] = "recording:EX-07"
        graph_rules.save_resolutions(self.res, records)
        g, _ = self.build()
        legacy = [e for e in g.doc["edges"] if "custom-route" in e["description"]]
        self.assertFalse(any(e.get("provisional") for e in legacy))
        self.assertIn("confirmed by recording:EX-07", legacy[0]["description"])
        f = self.tmp / "app/src/Shop/Controllers/LegacyController.cs"
        f.write_text(f.read_text().replace("orders/archive", "orders/old"))
        g, pending = self.build()
        self.assertTrue(pending and pending[0]["stale"], "the code changed: the old answer no longer applies")
        self.assertFalse(any("custom-route" in e["description"] for e in g.doc["edges"]))

    def test_an_answer_outside_the_schema_is_not_recorded(self):
        _, pending = self.build()
        records = {}
        failed = graph_rules.ask_pending(pending, records, self.answer('{"kind": "controller"}'))
        self.assertEqual(records, {})
        self.assertIn("schema", failed[0][1])
        failed = graph_rules.ask_pending(pending, records, self.answer("I think it's an endpoint."))
        self.assertIn("no JSON", failed[0][1])

    def test_an_ask_rule_needs_a_question_and_not_both_emit_and_ask(self):
        bad = self.tmp / "bad.yaml"
        bad.write_text("enricher: x\nlanguage: c_sharp\nrules: [{id: r, query: '(identifier)', ask: {}}]\n")
        with self.assertRaisesRegex(graph_rules.RulePackError, "emit` or `ask"):
            graph_rules.load(bad)
        bad.write_text("enricher: x\nlanguage: c_sharp\nrules: [{id: r, query: '(identifier)', ask: {q: 1}}]\n")
        with self.assertRaisesRegex(graph_rules.RulePackError, "question"):
            graph_rules.load(bad)


class ConfirmFromRecordingsTest(unittest.TestCase):
    def test_an_endpoint_resolution_a_recording_exercises_is_confirmed(self):
        with tempfile.TemporaryDirectory() as d:
            rec = pathlib.Path(d, "rec")
            rec.mkdir()
            (rec / "legacy.json").write_text(json.dumps({"archive": {
                "request": {"method": "POST", "path": "/shop/orders/archive"}, "response": {"status": 200}}}))
            records = {
                "a": {"key": "a", "answer": {"kind": "endpoint", "route": "/orders/archive", "http_method": "post"},
                      "confirmed_by": None},
                "b": {"key": "b", "answer": {"kind": "endpoint", "route": "/orders/archive", "http_method": "GET"},
                      "confirmed_by": None},
                "c": {"key": "c", "answer": {"kind": "table", "reads": ["Order"]}, "confirmed_by": None},
                "d": {"key": "d", "answer": {"kind": "endpoint", "route": "/orders/archive", "http_method": "POST"},
                      "confirmed_by": "operator:alice"}}
            self.assertEqual(graph_rules.confirm_from_recordings(records, rec), ["a"])
        self.assertEqual(records["a"]["confirmed_by"], "recording:legacy.json#archive")
        self.assertIsNone(records["b"]["confirmed_by"], "the verb must agree")
        self.assertEqual(records["d"]["confirmed_by"], "operator:alice", "an existing confirmation is kept")


class EngineFeaturesTest(unittest.TestCase):
    """The aspnet-mvc5 onboarding run needed these; each is generic (ADR-0101)."""

    def test_literal_braces_absent_and_conditions(self):
        m = graph_rules.Match(graph_rules.Engine(None, FIX, {}), "r", "a.cs", FIX / "a.cs", {})
        self.assertEqual(m.fill("/Items/Details/{=id}"), "/Items/Details/{id}")
        self.assertEqual(m.fill("{verb|absent}"), "")
        m.extracted = {"verb": "HttpPost"}
        with self.assertRaises(graph_rules.Unresolved):
            m.fill("{verb|absent}")
        self.assertEqual(m.fill("{verb|strip_prefix:Http|upper}"), "POST")

    def test_where_extract_and_if(self):
        with tempfile.TemporaryDirectory() as d:
            src = pathlib.Path(d, "src")
            src.mkdir()
            (src / "A.cs").write_text(
                "class A {\n  [X, Verb(\"post\")] public void Keep() { Save(); }\n  public void Drop() { }\n}\n")
            pack = pathlib.Path(d, "p.yaml")
            pack.write_text(graph_rules.yaml.safe_dump({"enricher": "t", "language": "c_sharp", "rules": [
                {"id": "m", "query": "(method_declaration name: (identifier) @name)",
                 "where": {"method": r"Save\(", "not_method": "Nope"},
                 "extract": {"method": r'Verb\("(?P<verb>\w+)"\)'},
                 "emit": [{"node": {"type": "endpoint", "name": "{verb|upper} /{name}"}},
                          {"node": {"type": "page", "name": "never", "if": "{undefined}"}}]}]}))
            g = enrich_graph.Graph({"nodes": [], "edges": []})
            unresolved, _ = graph_rules.enrich(g, src, pack)
        self.assertEqual([n["name"] for n in g.doc["nodes"]], ["POST /Keep"], "Drop has no Save(); `if` held nothing")
        self.assertEqual(unresolved, 0, "an unmet condition isn't counted as unresolved")

    def test_a_handler_in_the_answer_takes_the_link(self):
        g = enrich_graph.Graph({"nodes": [{"id": "m:h", "type": "method", "name": "ItemsController.Expiring"}],
                                "edges": []})
        e = graph_rules.Engine(g, FIX, {"enricher": "t"})
        self.assertIn("handler", graph_rules.RESOLUTION_SCHEMA["properties"])


class ProvisionalGateTest(unittest.TestCase):
    def test_the_graph_gate_leaves_provisional_edges_out(self):
        import graph_gate
        with tempfile.TemporaryDirectory() as d:
            full = pathlib.Path(d)
            full.joinpath("knowledge-graph.json").write_text(json.dumps({"nodes": [], "edges": [
                {"source": "a", "target": "b", "type": "routes"},
                {"source": "b", "target": "t", "type": "reads_from", "provisional": True}]}))
            _, edges = graph_gate.load_graph("source", d)
        self.assertEqual([e["type"] for e in edges], ["routes"])


if __name__ == "__main__":
    unittest.main()


class FunctionsRoutePrefixTest(unittest.TestCase):
    """The Functions pack read only the default /api prefix; host.json's routePrefix changes it."""

    def test_the_nearest_host_json_sets_the_prefix(self):
        import tempfile, pathlib as pl
        with tempfile.TemporaryDirectory() as d:
            root = pl.Path(d)
            app = root / "src/App"
            app.mkdir(parents=True)
            src = app / "F.cs"
            src.write_text("")
            self.assertEqual(graph_rules.functions_route_prefix(src, root), "/api/")
            (app / "host.json").write_text('{"extensions": {"http": {"routePrefix": ""}}}')
            self.assertEqual(graph_rules.functions_route_prefix(src, root), "/")
            (app / "host.json").write_text('{"extensions": {"http": {"routePrefix": "/v1/"}}}')
            self.assertEqual(graph_rules.functions_route_prefix(src, root), "/v1/")
            (app / "host.json").write_text('{"version": "2.0"}')
            self.assertEqual(graph_rules.functions_route_prefix(src, root), "/api/")
            self.assertEqual(graph_rules.functions_route_prefixes(root), {"api"})
            (root / ".source").mkdir()
            (root / ".source/host.json").write_text('{"extensions": {"http": {"routePrefix": "legacy"}}}')
            self.assertEqual(graph_rules.functions_route_prefixes(root), {"api"}, "the legacy source isn't read")
