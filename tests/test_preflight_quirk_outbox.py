"""In a local session started by afs-orchestrate, afs-preflight empties the quirk outbox itself (M7: on both of the
.NET stand-in's slices the sub-agent's push was refused while its draft waited for an orchestrator that never saw
it)."""
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
FAKE_OPEN = """#!/usr/bin/env python3
import pathlib
for d in pathlib.Path('.migration/quirks').glob('*.md'):
    d.unlink()
p = pathlib.Path('.migration/ledger/books-create.yaml')
p.write_text(p.read_text() + 'quirks: [o/r#80]\\n')
"""


def git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


class QuirkOutbox(unittest.TestCase):
    def setUp(self):
        self.repo = pathlib.Path(tempfile.mkdtemp())
        git("init", "-q", cwd=self.repo)
        for k, v in (("user.name", "t"), ("user.email", "t@e")):
            git("config", k, v, cwd=self.repo)
        (self.repo / ".migration/quirks").mkdir(parents=True)
        (self.repo / ".migration/ledger").mkdir()
        (self.repo / ".migration/quirks/isbn.md").write_text("# ISBN accepts short text\n")
        (self.repo / ".migration/ledger/books-create.yaml").write_text("id: books-create\n")
        (self.repo / ".migration/ledger/other.yaml").write_text("id: other\n")
        git("add", ".", cwd=self.repo)
        git("commit", "-qm", "analyst", cwd=self.repo)
        (self.repo / ".migration/ledger/other.yaml").write_text("id: other\nnote: unstaged, not mine\n")
        tools = pathlib.Path(tempfile.mkdtemp())
        (tools / "afs-quirk-open").write_text(FAKE_OPEN)
        loader = importlib.machinery.SourceFileLoader("afs_preflight", str(ROOT / "tools/afs-preflight"))
        self.pf = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_preflight", loader))
        loader.exec_module(self.pf)
        self.pf.HERE = tools
        self.cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self.cwd)

    def test_an_orchestrated_session_opens_and_commits_exactly_what_changed(self):
        self.pf.empty_quirk_outbox({**os.environ, "AFS_ORCHESTRATED": "1"})
        self.assertFalse(list((self.repo / ".migration/quirks").glob("*.md")))
        last = git("show", "--name-status", "--format=%s", "HEAD", cwd=self.repo)
        self.assertIn("Open quirk drafts as issues", last)
        self.assertIn("D\t.migration/quirks/isbn.md", last)
        self.assertIn("M\t.migration/ledger/books-create.yaml", last)
        self.assertNotIn("other.yaml", last)                       # someone else's edit stays uncommitted
        self.assertIn("other.yaml", git("status", "--porcelain", cwd=self.repo))

    def test_elsewhere_the_drafts_are_left_for_the_orchestrator(self):
        env = {k: v for k, v in os.environ.items() if k != "AFS_ORCHESTRATED"}
        self.pf.empty_quirk_outbox(env)
        self.assertTrue((self.repo / ".migration/quirks/isbn.md").exists())


if __name__ == "__main__":
    unittest.main()
