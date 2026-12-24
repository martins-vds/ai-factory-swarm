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


if __name__ == "__main__":
    unittest.main()
