"""afs-mutation: C# string survivors that are probably equivalent are marked, from the M7 adopt run (adopt#71)."""
import os
import pathlib
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

ROOT = pathlib.Path(__file__).resolve().parent.parent
am = SourceFileLoader("afs_mutation", str(ROOT / "tools/afs-mutation")).load_module()


class EquivalenceHintTest(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self._d.name)
        src = pathlib.Path("src/App")
        src.mkdir(parents=True)
        (src / "Mutations.cs").write_text(
            "namespace App;\n"
            "public sealed class BookValidationException(IReadOnlyDictionary<string, string[]> errors)\n"
            "    : ValidationException(\"Book validation failed.\")\n"
            "{\n"
            "    public string Field(string key) => key switch { \"title\" => \"Title\", _ => key };\n"
            "}\n")
        (src / "Create.cs").write_text(
            "namespace App;\n"
            "sealed class ProblemResult : ObjectResult\n"
            "{\n"
            "    public ProblemResult(object v) : base(v) { ContentTypes.Add(\"application/problem+json\"); }\n"
            "    public override async Task ExecuteResultAsync(ActionContext c)\n"
            "    { c.HttpContext.Response.ContentType = \"application/problem+json\"; }\n"
            "}\n")

    def tearDown(self):
        os.chdir(self.cwd)
        self._d.cleanup()

    def test_an_exception_message_is_probably_equivalent(self):
        self.assertIn("exception's message", am.equivalence_hint("src/App/Mutations.cs:3 String 1"))

    def test_content_types_an_overridden_execute_never_reads(self):
        self.assertIn("ContentTypes", am.equivalence_hint("src/App/Create.cs:4 String 2"))

    def test_an_override_that_calls_the_base_still_reads_content_types(self):
        pathlib.Path("src/App/R.cs").write_text(
            "sealed class R : ObjectResult {\n"
            "    public R(object v) : base(v) { ContentTypes.Add(\"application/json\"); }\n"
            "    public override Task ExecuteResultAsync(ActionContext c) => base.ExecuteResultAsync(c);\n}\n")
        self.assertIsNone(am.equivalence_hint("src/App/R.cs:2 String 7"))

    def test_a_served_string_gets_no_hint(self):
        self.assertIsNone(am.equivalence_hint("src/App/Mutations.cs:5 String 3"))      # a field label: served
        self.assertIsNone(am.equivalence_hint("src/App/Create.cs:6 String 4"))         # the content type it writes
        self.assertIsNone(am.equivalence_hint("src/app.py:3 String 5"))                 # Python: no C# pattern
        self.assertIsNone(am.equivalence_hint("src/App/Missing.cs:1 String 6"))


if __name__ == "__main__":
    unittest.main()
