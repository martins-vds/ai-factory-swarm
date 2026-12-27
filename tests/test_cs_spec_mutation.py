"""cs_spec_mutation: C# mutants killed by the customer spec alone (ADR-0063 amendment)."""
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import cs_spec_mutation as m  # noqa: E402

SRC = b'''using System;
public class Books {
    [Function("GetBook")]
    public object Get([HttpTrigger(AuthorizationLevel.Function, "get", Route = "books/{id:int}")] object req, int id) {
        if (id <= 0 || !Exists(id)) return NotFound();
        var label = "Book " + id;
        return Ok(id == 1 ? "first" : $"book {id}", true);
    }
}
'''


class MutantsTest(unittest.TestCase):
    def test_operators_literals_and_negation_are_mutated_but_not_wiring_or_concatenation(self):
        found = m.mutants(SRC)
        made = [(x[4], x[5], x[2].decode()) for x in found]
        self.assertIn(("Relational", "<=", ">"), made)
        self.assertIn(("Logical", "||", "&&"), made)
        self.assertIn(("Negation", "!Exists(id)", "Exists(id)"), made)
        self.assertIn(("Equality", "==", "!="), made)
        self.assertIn(("Boolean", "true", "false"), made)
        self.assertIn(("String", '"first"', '""'), made)
        originals = {x[5] for x in found}
        self.assertNotIn('"GetBook"', originals, "a function name in an attribute is wiring, not behaviour")
        self.assertNotIn('"get"', originals)
        self.assertNotIn('"books/{id:int}"', originals)
        self.assertFalse(any(x[4] == "Arithmetic" for x in found), '"Book " + id is a concatenation')

    def test_sampling_is_even_and_fixed(self):
        items = list(range(100))
        self.assertEqual(m.sample(items, 4), [0, 25, 50, 75])
        self.assertEqual(m.sample(items, 4), m.sample(items, 4))
        self.assertEqual(m.sample(items[:3], 4), [0, 1, 2])

    def test_a_spec_run_is_classified_by_its_result_line(self):
        self.assertEqual(m.classify(1, "AFS-RESULT gate=spec cases=71 failed=2 pending=0"), "killed")
        self.assertEqual(m.classify(0, "AFS-RESULT gate=spec cases=71 failed=0 pending=0"), "survived")
        self.assertEqual(m.classify(1, "error CS1002: ; expected"), "skipped", "no spec result: a compile error")


class RunTest(unittest.TestCase):
    def test_each_mutant_runs_the_spec_and_the_file_is_restored(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d, "Books.cs")
            f.write_bytes(SRC)
            # a fake spec: it fails (kills) only when the `<=` guard was changed, and can't "build" a negation removal
            fake = pathlib.Path(d, "spec.py")
            fake.write_text(
                "import sys,pathlib\n"
                f"t=pathlib.Path({str(f)!r}).read_text()\n"
                "if 'id > 0' in t: print('AFS-RESULT gate=spec cases=3 failed=1'); sys.exit(1)\n"
                "if '|| Exists(id)' in t: print('error CS0000: build failed'); sys.exit(1)\n"
                "print('AFS-RESULT gate=spec cases=3 failed=0')\n")
            import io
            killed, survived, skipped, locations, diffs = m.run([str(f)], [sys.executable, str(fake)], max_mutants=0,
                                                                out=io.StringIO())
            self.assertEqual(f.read_bytes(), SRC, "restored after every mutant")
            self.assertEqual((killed, skipped), (1, 1))
            self.assertEqual(survived, len(m.mutants(SRC)) - 2)
            self.assertTrue(all(loc.startswith(str(f)) for loc in locations))
            self.assertTrue(any("- " in diffs[loc] and "+ " in diffs[loc] for loc in locations))
