#!/usr/bin/env python3
"""Check that every repo path a ticket names exists before work starts (afs-setup-check).

Usage: pipe the ticket body in, from the repo root:
  python .migration/harness/tools/check_inputs.py < ticket.md
  python .migration/harness/tools/check_inputs.py --text "$(gh issue view 22 --json body -q .body)"

Takes every `backticked` token that looks like a repo path (contains a "/" or starts with "."; no spaces,
no URL, no placeholder such as <ticket>) and checks it exists, as a file, folder, glob, or the prefix of an existing name (`docs/adr/0001`
matches `docs/adr/0001-some-decision.md`). Paths under
`.source/` are checked in the source checkout. Exit 1 if any is missing, listing them, so the agent
stops and hands off instead of concluding an input "is not present" without looking. Standard library only.
"""
import argparse
import glob
import os
import re
import sys

TOKEN = re.compile(r"`([^`\s]+)`")
SKIP = re.compile(r"(://|[<>{}$|]|^-|\(|\)|::|=)")
# Paths the ticket asks the agent to create, by convention.
OUTPUT_PREFIXES = (".migration/returns/", ".migration/handoffs/", ".migration/quirks/", ".migration/evidence/",
                   ".migration/runs/")


def candidates(text):
    seen = []
    for tok in TOKEN.findall(text):
        tok = tok.rstrip(".,;:")
        # a token starting with "/" is a route (`/about`, synthetic LI-AUDIT2), never a repo path
        if SKIP.search(tok) or tok.startswith("/") or not ("/" in tok or tok.startswith(".")):
            continue
        if tok.startswith(OUTPUT_PREFIXES) or tok.startswith("http"):
            continue
        if re.match(r"^[\w.-]+/[\w.-]+#\d+$", tok):   # owner/repo#N
            continue
        if tok not in seen:
            seen.append(tok)
    return seen


def exists(path):
    """A file, folder or glob; or a prefix of one (tickets often say `docs/adr/0001` for `0001-*.md`)."""
    path = path.rstrip("/")
    return os.path.exists(path) or bool(glob.glob(path)) or bool(glob.glob(glob.escape(path) + "*"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--text", help="ticket body (default: stdin)")
    ap.add_argument("--ignore", action="append", default=[], help="a named path the ticket asks you to create")
    a = ap.parse_args()
    text = a.text if a.text is not None else sys.stdin.read()
    paths = [p for p in candidates(text) if p not in a.ignore]
    missing = [p for p in paths if not exists(p)]
    for p in paths:
        print(f"{'ok     ' if p not in missing else 'MISSING'} {p}")
    print(f"{len(paths)} named path(s), {len(missing)} missing")
    if missing:
        print("If the ticket asks you to create a path, re-run with --ignore <path>. Otherwise stop and hand "
              "off: an input your ticket names is missing.")
    return 1 if missing else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
