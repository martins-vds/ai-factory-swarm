"""align_domain: domain flow entry points take the knowledge graph's endpoint names (M7, stand-in #58)."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import align_domain  # noqa: E402

KG = {"nodes": [{"type": "endpoint", "name": "GET /api/books"},
                {"type": "endpoint", "name": "GET /api/books/{id}"},
                {"type": "endpoint", "name": "DELETE /api/books/{id}"},
                {"type": "method", "name": "BooksFunctions.List"}]}


def flow(entry):
    return {"type": "flow", "name": "f", "domainMeta": {"entryPoint": entry}}


class AlignDomain(unittest.TestCase):
    def test_the_llms_labels_take_the_endpoints_names(self):
        dg = {"nodes": [flow("GET /books"), flow("GET /books/{id:int}"), flow("get /Books/{bookId}/")]}
        self.assertEqual(align_domain.align(KG, dg), 3)
        metas = [n["domainMeta"] for n in dg["nodes"]]
        self.assertEqual(metas[0], {"entryPoint": "GET /api/books", "entryPointLabel": "GET /books"})
        self.assertEqual(metas[1]["entryPoint"], "GET /api/books/{id}")
        self.assertEqual(metas[2]["entryPoint"], "GET /api/books/{id}")    # a parameter is its position

    def test_file_paths_ambiguous_and_unmatched_labels_are_left_alone(self):
        dg = {"nodes": [flow("src/BookCatalog.Web/Controllers/BooksController.cs"), flow("/books/{id}"),
                        flow("POST /orders"), {"type": "step", "domainMeta": {"entryPoint": "GET /books"}}]}
        self.assertEqual(align_domain.align(KG, dg), 0)        # `/books/{id}` with no verb: GET and DELETE match

    def test_an_exact_name_is_unchanged(self):
        dg = {"nodes": [flow("GET /api/books")]}
        self.assertEqual(align_domain.align(KG, dg), 0)
        self.assertNotIn("entryPointLabel", dg["nodes"][0]["domainMeta"])


class MergeEndpoints(unittest.TestCase):
    """M7, run 51485219274: the LLM's domain graph held endpoints `GET /books` and `GET /books/{id}`; the gate read
    them as two entry points owned by no slice."""

    def test_a_domain_endpoint_naming_a_knowledge_endpoint_is_merged_into_it(self):
        kg = {"nodes": [{"id": "endpoint:f.cs:GET /api/books", "type": "endpoint", "name": "GET /api/books"},
                        {"id": "endpoint:f.cs:GET /api/books/{id}", "type": "endpoint", "name": "GET /api/books/{id}"}]}
        dg = {"nodes": [{"id": "d:ep1", "type": "endpoint", "name": "GET /books"},
                        {"id": "d:ep2", "type": "endpoint", "name": "GET /books/{id}"},
                        {"id": "d:ep3", "type": "endpoint", "name": "POST /orders"},
                        {"id": "d:flow", "type": "flow", "name": "Browse"}],
              "edges": [{"source": "d:flow", "target": "d:ep1", "type": "flow_step"},
                        {"source": "d:ep2", "target": "d:flow", "type": "triggers"}]}
        self.assertEqual(align_domain.merge_endpoints(kg, dg), 2)
        self.assertEqual([n["id"] for n in dg["nodes"]], ["d:ep3", "d:flow"])    # the unmatched one stays
        self.assertEqual([(e["source"], e["target"]) for e in dg["edges"]],
                         [("d:flow", "endpoint:f.cs:GET /api/books"), ("endpoint:f.cs:GET /api/books/{id}", "d:flow")])


    def test_an_unreadable_knowledge_graph_is_a_clean_error_not_a_traceback(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            dg = pathlib.Path(d) / "domain-graph.json"
            dg.write_text(json.dumps({"nodes": [flow("GET /books")], "edges": []}))
            self.assertEqual(align_domain.main([str(pathlib.Path(d) / "missing.json"), str(dg)]), 2)
            (pathlib.Path(d) / "bad.json").write_text("{not json")
            self.assertEqual(align_domain.main([str(pathlib.Path(d) / "bad.json"), str(dg)]), 2)


if __name__ == "__main__":
    unittest.main()
