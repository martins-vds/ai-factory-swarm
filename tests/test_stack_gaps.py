"""tools/stack_gaps.py: what the selected stack packs leave uncovered, from the profile and the graph (ADR-0101)."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import stack_gaps  # noqa: E402

PROFILE = {"source": {"stacks": ["net-framework-4.8", "aspnet-mvc-5", "ef-6"]},
           "target": {"stacks": {"backend": ["dotnet-11", "azure-functions-4"]}}}
GRAPH = {"nodes": [
    {"id": "file:src/A.cs", "type": "file", "filePath": "src/A.cs"},
    {"id": "file:src/B.cs", "type": "file", "filePath": "src/B.cs"},
    {"id": "file:web/app.js", "type": "file", "filePath": "web/app.js"},
    {"id": "endpoint:GET /orders", "type": "endpoint", "name": "GET /orders", "filePath": "src/A.cs"},
    {"id": "endpoint:GET /health", "type": "endpoint", "name": "GET /health", "filePath": "src/A.cs"},
    {"id": "method:A.List", "type": "method", "name": "A.List", "filePath": "src/A.cs"},
    {"id": "table:Order", "type": "table", "name": "Order", "filePath": "src/Db.cs"}],
    "edges": [
    {"source": "endpoint:GET /orders", "target": "method:A.List", "type": "routes"},
    {"source": "method:A.List", "target": "table:Order", "type": "reads_from"},
    {"source": "endpoint:GET /health", "target": "table:Order", "type": "reads_from", "provisional": True}]}


class StackGapsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        (self.tmp / "full").mkdir()
        (self.tmp / "full/knowledge-graph.json").write_text(json.dumps(GRAPH))
        self.stacks = self.tmp / "stacks"
        self.stacks.mkdir()
        (self.stacks / "dotnet.json").write_text(json.dumps({
            "stack": "dotnet", "layer": "language", "skills": [],
            "matches": {"source": ["net-framework-*"], "target": ["dotnet-*"]}}))

    def test_the_report_names_unmatched_stacks_language_support_and_dataless_entry_points(self):
        f = stack_gaps.report("source", PROFILE, self.tmp / "full", self.stacks)
        self.assertEqual(f["unmatched_stacks"], ["aspnet-mvc-5", "ef-6"])
        langs = {r["language"]: r for r in f["languages"]}
        self.assertEqual(langs["csharp"]["files"], 2)
        self.assertFalse(langs["csharp"]["graph_rules"], "no pack gives this side graph rules")
        self.assertTrue(langs["csharp"]["layering"])
        self.assertIn("layering", langs["javascript"]["gaps"])
        self.assertEqual([e["name"] for e in f["entry_points_without_data"]], ["GET /health"],
                         "a provisional link doesn't count")
        self.assertEqual(f["provisional_edges"], 1)
        t = stack_gaps.report("target", PROFILE, self.tmp / "full", self.stacks)
        self.assertEqual(t["unmatched_stacks"], ["azure-functions-4"])
        cs = next(r for r in t["languages"] if r["language"] == "csharp")
        self.assertTrue(cs["mutation"] and cs["runtime"], "Stryker.NET and the dotnet runtime entry")

    def test_the_cli_writes_yaml_and_strict_fails_on_gaps(self):
        prof = self.tmp / "profile.yaml"
        prof.write_text(yaml.safe_dump(PROFILE))
        out = self.tmp / "gaps.yaml"
        cmd = [sys.executable, str(ROOT / "tools/stack_gaps.py"), "--side", "source", "--graph",
               str(self.tmp / "full"), "--profile", str(prof), "--stacks", str(self.stacks), "--out", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("AFS-RESULT gate=stack-gaps side=source", r.stdout)
        self.assertIn("unmatched=2", r.stdout)
        self.assertEqual(yaml.safe_load(out.read_text())["unmatched_stacks"], ["aspnet-mvc-5", "ef-6"])
        self.assertEqual(subprocess.run(cmd + ["--strict"], capture_output=True).returncode, 1)
        r = subprocess.run(cmd[:5] + [str(self.tmp / "none")] + cmd[6:], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class RecallTest(unittest.TestCase):
    """ADR-0101: every request the legacy app was recorded making must reach an endpoint that reaches data."""

    def test_recorded_requests_are_matched_to_endpoints_with_data(self):
        with tempfile.TemporaryDirectory() as d:
            rec = pathlib.Path(d, "rec")
            rec.mkdir()
            (rec / "http.json").write_text(json.dumps({
                "GET /orders": {"request": {"method": "GET", "path": "/app/orders?page=2"}, "response": {}},
                "GET /health": {"request": {"method": "GET", "path": "/health"}, "response": {}},
                "group": {"POST /refunds": {"request": {"method": "post", "path": "/refunds"}, "response": {}}}}))
            pathlib.Path(d, "full").mkdir()
            pathlib.Path(d, "full/knowledge-graph.json").write_text(json.dumps(GRAPH))
            f = stack_gaps.report("source", PROFILE, pathlib.Path(d, "full"), None, rec)
        r = f["recall"]
        self.assertEqual((r["recorded_requests"], r["reaching_data"]), (3, 1), "/app/orders reaches GET /orders")
        self.assertEqual({m["request"]: m["why"] for m in r["misses"]},
                         {"GET /health": "its endpoint reaches no data", "POST /refunds": "no endpoint in the graph"})
        self.assertEqual(r["misses"][0]["recording"], "http.json#GET /health")


if __name__ == "__main__":
    unittest.main()
