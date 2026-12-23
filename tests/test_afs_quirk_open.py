"""afs-quirk-open: a quirk draft becomes an issue, linked in the ledger, and the draft goes (M7)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "afs-quirk-open"

DRAFT = """# JSON field contract for book reads

## Question
Which JSON field names? Preserve, fix, or something else?

## Evidence
- Source: `Models/Book.cs:6-35`

## Impact
- Ledger capabilities: `books.list`, `books.details`
- Blocks: implementation

## Options
1. Preserve exactly
2. Fix
3. Other
"""

# A fake gh: `issue list` answers from $GH_ISSUES (JSON), `issue create` records its args and answers a URL.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
log = os.environ["GH_LOG"]
open(log, "a").write(json.dumps(a) + "\n")
if a[:2] == ["repo", "view"]:
    print("acme/target")
elif a[:2] == ["issue", "list"]:
    print(os.environ.get("GH_ISSUES", "[]"))
elif a[:2] == ["issue", "create"]:
    print("https://github.com/acme/target/issues/42")
'''


class QuirkOpen(unittest.TestCase):
    def repo(self, ledger_quirks=None):
        d = pathlib.Path(tempfile.mkdtemp())
        (d / ".migration/quirks").mkdir(parents=True)
        (d / ".migration/quirks/read-json.md").write_text(DRAFT)
        (d / ".migration/ledger").mkdir()
        (d / ".migration/ledger/books.list.yaml").write_text(
            "id: books.list\nstatus: analyzed\n" + (ledger_quirks or "") + "rules:\n  - id: r1\n    rule: lists\n")
        (d / ".migration/ledger/books.details.yaml").write_text("id: books.details\nstatus: analyzed\nquirks: []\n")
        b = d / "bin"
        b.mkdir()
        (b / "gh").write_text(FAKE_GH)
        (b / "gh").chmod(0o755)
        return d

    def run_tool(self, d, *args, issues="[]"):
        env = dict(os.environ, PATH=f"{d / 'bin'}:{os.environ['PATH']}", GH_LOG=str(d / "gh.log"), GH_ISSUES=issues)
        env.pop("GITHUB_ACTIONS", None)
        return subprocess.run([sys.executable, str(TOOL), *args], cwd=d, capture_output=True, text=True, env=env)

    def calls(self, d):
        return [json.loads(l) for l in (d / "gh.log").read_text().splitlines()]

    def quirks(self, d, cap):
        return yaml.safe_load((d / f".migration/ledger/{cap}.yaml").read_text()).get("quirks")

    def test_opens_the_issue_links_every_listed_entry_and_removes_the_draft(self):
        d = self.repo()
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        create = [c for c in self.calls(d) if c[:2] == ["issue", "create"]][0]
        self.assertEqual(create[create.index("--title") + 1], "JSON field contract for book reads")
        self.assertTrue(create[create.index("--body") + 1].startswith("## Question"))
        self.assertEqual(create[create.index("--label") + 1], "wayfinder:grilling")
        self.assertEqual(self.quirks(d, "books.list"), ["acme/target#42"])
        self.assertEqual(self.quirks(d, "books.details"), ["acme/target#42"])
        self.assertIn("rules:\n  - id: r1", (d / ".migration/ledger/books.list.yaml").read_text())   # layout kept
        self.assertFalse((d / ".migration/quirks/read-json.md").exists())

    def test_an_issue_already_opened_is_reused_and_the_outbox_still_empties(self):
        d = self.repo(ledger_quirks="quirks:\n  - acme/target#7\n")
        r = self.run_tool(d, issues=json.dumps([{"number": 23, "title": "JSON field contract for book reads"}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(any(c[:2] == ["issue", "create"] for c in self.calls(d)))
        self.assertEqual(self.quirks(d, "books.list"), ["acme/target#7", "acme/target#23"])
        self.assertIn("reused #23", r.stdout)
        self.assertFalse((d / ".migration/quirks/read-json.md").exists())

    def test_a_missing_ledger_entry_opens_nothing_and_keeps_the_draft(self):
        d = self.repo()
        (d / ".migration/ledger/books.details.yaml").unlink()
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no ledger entry with id `books.details`", r.stderr)
        self.assertFalse(any(c[:2] == ["issue", "create"] for c in self.calls(d)))
        self.assertTrue((d / ".migration/quirks/read-json.md").exists())

    def test_a_draft_that_names_no_ledger_entry_is_refused(self):
        d = self.repo()
        (d / ".migration/quirks/read-json.md").write_text(DRAFT.replace("Ledger capabilities: `books.list`, `books.details`", "Nothing"))
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("names no `Ledger capabilities:`", r.stderr)

    def test_dry_run_changes_nothing(self):
        d = self.repo()
        r = self.run_tool(d, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would open", r.stdout)
        self.assertTrue((d / ".migration/quirks/read-json.md").exists())
        self.assertEqual(self.quirks(d, "books.details"), [])

    def test_an_empty_outbox_is_fine(self):
        d = self.repo()
        (d / ".migration/quirks/read-json.md").unlink()
        self.assertIn("outbox is empty", self.run_tool(d).stdout)


if __name__ == "__main__":
    unittest.main()
