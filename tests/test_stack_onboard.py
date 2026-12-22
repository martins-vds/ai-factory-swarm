"""tools/stack_onboard.py: draft a stack pack, and hold every pack's rules to its golden fixtures (ADR-0101)."""
import json
import pathlib
import shutil
import sys
import tempfile
import types
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import enrich_graph  # noqa: E402
import stack_onboard  # noqa: E402

MINI = ROOT / "tests/fixtures/graph_rules"


class HarnessPacksTest(unittest.TestCase):
    def test_every_pack_enricher_exists_as_code_or_a_rule_pack(self):
        for f in sorted((ROOT / "stacks").glob("*.json")):
            pack = json.loads(f.read_text())
            for side, names in ((pack.get("graph") or {}).get("enrich") or {}).items():
                for name in names:
                    with self.subTest(pack=f.name, enricher=name):
                        self.assertTrue(name in enrich_graph.ENRICHERS or (ROOT / "tools/rules" / f"{name}.yaml").is_file())

    def test_every_rule_pack_matches_its_golden_fixtures(self):
        """Harness CI: a pack's rules can't drift from the fixtures its reviewer read."""
        names = stack_onboard.packs_with_fixtures()
        for name in names:
            with self.subTest(pack=name):
                self.assertTrue((ROOT / "tools/rules" / f"{name}.yaml").is_file(), "fixtures without a rule pack")
        self.assertEqual(stack_onboard.check(names), 0)
        for name in names:
            with self.subTest(pack=name, drill=True):
                self.assertEqual(stack_onboard.drill(name), [], "a rule the fixtures don't pin")


class DraftAndCheckTest(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def args(self, **kw):
        base = dict(name="shop-mvc", layer="framework", side="target", matches=["shop-mvc-*"], language="c_sharp",
                    files="**/*.cs", gaps=None)
        return types.SimpleNamespace(**{**base, **kw})

    def test_draft_writes_the_pack_rules_and_fixtures_and_never_overwrites(self):
        gaps = self.root / "gaps.yaml"
        gaps.write_text(yaml.safe_dump({"entry_points_without_data": [
            {"type": "endpoint", "name": "GET /orders", "file": "src/A.cs"}]}))
        stack_onboard.draft(self.args(gaps=str(gaps)), self.root)
        pack = json.loads((self.root / "stacks/shop-mvc.json").read_text())
        self.assertEqual((pack["layer"], pack["matches"], pack["graph"]["enrich"]),
                         ("framework", {"target": ["shop-mvc-*"]}, {"target": ["shop-mvc"]}))
        rules = yaml.safe_load((self.root / "tools/rules/shop-mvc.yaml").read_text())
        self.assertEqual((rules["enricher"], rules["language"], rules["rules"]), ("shop-mvc", "c_sharp", []))
        readme = (self.root / "tests/fixtures/stacks/shop-mvc/README.md").read_text()
        self.assertIn("endpoint `GET /orders`", readme)
        self.assertIn("never from private customer code", readme)
        (self.root / "stacks/shop-mvc.json").write_text("{}")
        stack_onboard.draft(self.args(), self.root)
        self.assertEqual((self.root / "stacks/shop-mvc.json").read_text(), "{}", "an existing file is kept")

    def test_check_records_then_holds_the_rules_to_the_fixtures(self):
        fx = self.root / "tests/fixtures/stacks/mini-mvc"
        shutil.copytree(MINI / "csharp", fx / "source")
        (self.root / "tools/rules").mkdir(parents=True)
        shutil.copy(MINI / "mini-mvc.yaml", self.root / "tools/rules/mini-mvc.yaml")
        (fx / "expected.yaml").write_text("pack: mini-mvc\nnodes: []\nedges: []\n")
        self.assertEqual(stack_onboard.check(["mini-mvc"], root=self.root), 1, "empty expectations: all unexpected")
        stack_onboard.check(["mini-mvc"], write=True, root=self.root)
        expected = yaml.safe_load((fx / "expected.yaml").read_text())
        self.assertIn({"type": "endpoint", "name": "POST /Orders/Create"}, expected["nodes"])
        self.assertIn({"type": "writes_to", "from": "method:OrdersController.Create", "to": "table:Order"},
                      expected["edges"])
        self.assertEqual(stack_onboard.check(["mini-mvc"], root=self.root), 0)
        self.assertEqual(stack_onboard.drill("mini-mvc", self.root), [], "every mini-mvc rule is pinned")
        rules = self.root / "tools/rules/mini-mvc.yaml"
        doc = yaml.safe_load(rules.read_text())
        doc["rules"].append(dict(doc["rules"][1], id="ef-read-again"))       # duplicates ef-read: pins nothing
        rules.write_text(yaml.safe_dump(doc, sort_keys=False))
        self.assertEqual(stack_onboard.drill("mini-mvc", self.root), ["ef-read", "ef-read-again"],
                         "each copy is redundant with the other")
        doc["rules"].pop()
        rules.write_text(yaml.safe_dump(doc, sort_keys=False))
        rules.write_text(rules.read_text().replace("Add|Remove|Attach", "Remove|Attach"))
        self.assertEqual(stack_onboard.check(["mini-mvc"], root=self.root), 1, "a changed rule fails its fixtures")


if __name__ == "__main__":
    unittest.main()
