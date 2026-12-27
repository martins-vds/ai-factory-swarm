"""The shared quirk-draft parser (adopt#35: a draft with bare ids was refused by afs-quirk-open)."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import quirk_draft  # noqa: E402


class QuirkDraftTest(unittest.TestCase):
    def test_backticked_bare_and_none(self):
        doc = "# T\n\n## Impact\n- Ledger capabilities: {}\n\n## Next\nx\n"
        self.assertEqual(quirk_draft.capabilities(doc.format("`a.b`, `c`")), ["a.b", "c"])
        self.assertEqual(quirk_draft.capabilities(doc.format("book.create, book.update, book.delete")),
                         ["book.create", "book.update", "book.delete"])
        self.assertEqual(quirk_draft.capabilities(doc.format("book.create book.update.")), ["book.create", "book.update"])
        self.assertEqual(quirk_draft.capabilities("# T\n## Impact\nnone\n"), [])
        self.assertEqual(quirk_draft.capabilities(""), [])


if __name__ == "__main__":
    unittest.main()
