"""afs-graph-query: the committed graphs, queried the same way in every session (M7: Understand Anything's query
skills were never installed, so one Analyst read the JSON by hand and the next stopped)."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("afs_graph_query", str(ROOT / "tools/afs-graph-query"))
gq = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_graph_query", loader))
loader.exec_module(gq)

GRAPH = {"nodes": [
    {"id": "file:src/Web/BooksController.cs", "type": "file", "name": "BooksController.cs",
     "filePath": "src/Web/BooksController.cs", "summary": "CRUD for books", "tags": ["mvc"]},
    {"id": "function:src/Web/BooksController.cs:Edit", "type": "function", "name": "Edit",
     "filePath": "src/Web/BooksController.cs", "summary": "Updates a book", "tags": []},
    {"id": "class:src/Data/Db.cs:Db", "type": "class", "name": "Db", "filePath": "src/Data/Db.cs",
     "summary": "EF context", "tags": ["efcore"]}],
    "edges": [{"source": "function:src/Web/BooksController.cs:Edit", "target": "class:src/Data/Db.cs:Db",
               "type": "calls"}]}


class GraphQuery(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        d = self.root / ".migration/graphs/source/full"
        d.mkdir(parents=True)
        (d / "knowledge-graph.json").write_text(json.dumps(GRAPH))
        (d / "SNAPSHOT.txt").write_text("side: source\nsource_sha: abc123\n")

    def run_q(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = gq.main([*args, "--root", str(self.root)])
        return code, out.getvalue()

    def test_find_matches_names_summaries_and_tags_and_prints_the_build_commit(self):
        code, out = self.run_q("find", "efcore")
        self.assertEqual(code, 0)
        self.assertIn("built at abc123", out)
        self.assertIn("class:src/Data/Db.cs:Db", out)
        self.assertEqual(self.run_q("find", "book", "--type", "function")[1].count("(function)"), 1)
        self.assertEqual(self.run_q("find", "nothing-like-this")[0], 1)

    def test_node_and_file_show_edges_both_ways(self):
        _, out = self.run_q("node", "class:src/Data/Db.cs:Db")
        self.assertIn("class:src/Data/Db.cs:Db <--calls-- function:src/Web/BooksController.cs:Edit (Edit)", out)
        _, out = self.run_q("file", "Web/BooksController.cs")
        self.assertIn("--calls--> class:src/Data/Db.cs:Db (Db)", out)

    def test_a_missing_side_says_to_ask_for_the_workflow(self):
        with self.assertRaises(SystemExit) as e:
            self.run_q("find", "x", "--side", "target")
        self.assertIn("afs-understand workflow hasn't been run", str(e.exception))

    def test_info_lists_each_graph(self):
        self.assertIn("source/full: knowledge; built at abc123", self.run_q("info")[1])


if __name__ == "__main__":
    unittest.main()
