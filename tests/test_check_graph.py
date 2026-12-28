"""tools/check_graph.py: the graph tool's own working files are not part of the analyzed code."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import check_graph  # noqa: E402

# The shape found in the stand-in's committed source graph: UA analyzed its own scratch file.
GRAPH = {
    "project": {"name": "demo"},
    "nodes": [
        {"id": "file:src/Books.cs", "type": "file", "filePath": "src/Books.cs"},
        {"id": "endpoint:GET /books", "type": "endpoint", "filePath": "src/Books.cs"},
        {"id": "function:.ua/.trash-1/tmp/gen.cjs:fn", "type": "function", "filePath": ".ua/.trash-1/tmp/gen.cjs"},
        {"id": "file:.understand-anything/x.js", "type": "file"},
    ],
    "edges": [
        {"source": "file:src/Books.cs", "target": "endpoint:GET /books", "type": "routes"},
        {"source": "file:src/Books.cs", "target": "function:.ua/.trash-1/tmp/gen.cjs:fn", "type": "calls"},
    ],
}


class OwnFilesTest(unittest.TestCase):
    def test_own_files_are_recognised_by_path_or_id(self):
        own = [n["id"] for n in GRAPH["nodes"] if check_graph.own_file(n)]
        self.assertEqual(own, ["function:.ua/.trash-1/tmp/gen.cjs:fn", "file:.understand-anything/x.js"])

    def test_a_file_merely_named_like_ua_is_kept(self):
        self.assertFalse(check_graph.own_file({"id": "file:src/.uarc", "filePath": "src/.uarc"}))
        self.assertFalse(check_graph.own_file({"id": "file:docs/.ua/x", "filePath": "docs/.ua/x"}))

    def test_drop_removes_the_nodes_and_their_edges(self):
        g = json.loads(json.dumps(GRAPH))
        self.assertEqual(check_graph.drop_own_files(g), 2)
        self.assertEqual([n["id"] for n in g["nodes"]], ["file:src/Books.cs", "endpoint:GET /books"])
        self.assertEqual([e["type"] for e in g["edges"]], ["routes"])
        self.assertEqual(check_graph.drop_own_files(g), 0)

    def _gate(self, graph):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "knowledge-graph.json"
            p.write_text(json.dumps(graph))
            return subprocess.run([sys.executable, str(TOOLS / "check_graph.py"), str(p), "--gate"],
                                  capture_output=True, text=True)

    def test_the_gate_fails_a_graph_with_the_tools_own_nodes(self):
        r = self._gate(GRAPH)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("2 node(s) come from the graph tool's own working files", r.stdout)

    def test_the_gate_passes_once_they_are_dropped(self):
        g = json.loads(json.dumps(GRAPH))
        check_graph.drop_own_files(g)
        r = self._gate(g)
        self.assertEqual(r.returncode, 0, r.stdout)


if __name__ == "__main__":
    unittest.main()
