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

Not every path-shaped token is a file (M7: three Characterizer continuations stopped in a row):
* a **git branch** (`copilot/write-spec`, `afs/recordings-1`) is ok when the clone or `origin` has it;
* a **skill-relative doc** (`references/spec.md`) is ok when `.agents/skills/*/` or the harness has it.
With `--ref REF` the paths are checked in that commit's tree, not the working tree: afs-dispatch-cloud checks a
ticket against the branch the agent will start from, before dispatching it.
"""
import argparse
import fnmatch
import glob
import os
import re
import subprocess
import sys

TOKEN = re.compile(r"`([^`\s]+)`")
SKIP = re.compile(r"(://|[<>{}$|]|^-|\(|\)|::|=)")
# Paths the ticket asks the agent to create, by convention. A handoff isn't one: a ticket that names one names an
# earlier session's, an input (M7: a continuation named `.migration/handoffs/101.md`, which wasn't on its base).
OUTPUT_PREFIXES = (".migration/returns/", ".migration/quirks/", ".migration/evidence/", ".migration/runs/")


# a media type's top-level type is one of these few words; a repo folder named `text/` or `image/` with a file in it
# would still carry the file's extension (`text/a.md`)
# (`text/a.md`, `application/Program.cs`: a last `.ext` of 1-5 letters or digits); a media type's subtype ends in a
# word with `+` or `-` in it, or has no dot at all (`problem+json`, `vnd.api+json`, `html`) (WSL on #480)
MEDIA_TYPE = re.compile(r"^(?:application|text|image|audio|video|font|model|multipart|message)/[a-z0-9][a-z0-9.+-]*$")
FILE_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")


SCOPE_LINE = re.compile(r"^\s*AFS-SCOPE:\s*`?([^`\s]+)`?\s*$", re.M)


FILES_BLOCK = re.compile(r"^\s*[-*]\s+\*\*Files\*\*\s*:?\s*\n((?:[ \t]+[-*]\s+.*\n?)+)", re.M)


def write_scope(text):
    """The ticket's own write scope: `AFS-SCOPE:` lines (a hand-written ticket) and the Planner's `- **Files**` list
    (a published plan ticket, whose files the plan's tickets.yaml also holds). A path in it that doesn't exist yet
    is what the agent is meant to create, not a missing input (M7 stand-in #275: BCD-101's
    `.migration/spec/bookcatalog-data/`, the Characterizer's output, refused its dispatch until the operator passed
    --ignore; WSL on #497: the Planner's tickets have the list, not AFS-SCOPE)."""
    scope = [s.rstrip("/") for s in SCOPE_LINE.findall(text or "")]
    for block in FILES_BLOCK.findall(text or ""):
        scope += [t.rstrip("/") for t in TOKEN.findall(block)]
    return scope


def in_scope(path, scope):
    p = path.rstrip("/")
    return any(p == s or p.startswith(s + "/") or fnmatch.fnmatch(p, s) for s in scope)


# a path the text names as gone: "moved from `x`", "`x` (removed)", "deleted `x`" (WSL: a probe that
# explained the skills move from `.github/skills/` was refused as MISSING .github/skills/)
GONE = re.compile(r"(?i)(?:\b(?:moved|renamed|migrated)\s+(?:\w+\s+){0,3}from|\b(?:removed|deleted|retired|no\s+longer)\b)"
                  r"\s+(?:(?:the|a|an|file|folder|directory)\s+){0,2}`([^`\s]+)`|`([^`\s]+)`\s*(?:(?:file|folder|directory)\s+)?"
                  r"(?:(?:is|was|were|are|has\s+been|have\s+been)\s+|\()(?:removed|deleted|retired|gone|no\s+longer\s+exists?)\b")


def gone_paths(text):
    return {(a or b).rstrip(".,;:") for a, b in GONE.findall(text or "")}


def candidates(text):
    seen = []
    gone = gone_paths(text)
    for tok in TOKEN.findall(text):
        tok = tok.rstrip(".,;:")
        if tok in gone:
            continue
        # `file.cs:73`, `file.cs:51-55` or `file.cs#L73` points at a line of a file: the file is the input (M7: #71's
        # survivors refused a cloud dispatch as MISSING though every file existed)
        tok = re.sub(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$", "", tok)
        # a token starting with "/" is a route (`/about`, synthetic LI-AUDIT2), never a repo path
        if SKIP.search(tok) or tok.startswith("/") or not ("/" in tok or tok.startswith(".")):
            continue
        if tok.startswith(OUTPUT_PREFIXES) or tok.startswith("http"):
            continue
        if re.match(r"^[\w.-]+/[\w.-]+#\d+$", tok):   # owner/repo#N
            continue
        if MEDIA_TYPE.match(tok) and not FILE_EXT.search(tok):   # a media type, not a path (M7 adopt#89)
            continue
        if tok not in seen:
            seen.append(tok)
    return seen


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def is_branch(name):
    """A branch the clone or `origin` has, so a ticket naming its base branch isn't a missing file."""
    if not re.fullmatch(r"[\w./-]+", name):
        return False
    for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"):
        if git("rev-parse", "--verify", "--quiet", ref) is not None:
            return True
    out = git("ls-remote", "--heads", "origin", name)
    return bool(out and out.strip())


def tree_paths(ref):
    out = git("ls-tree", "-r", "--name-only", ref)
    if out is None:
        raise SystemExit(f"check_inputs: can't read the tree of {ref} (fetch it first)")
    names = out.splitlines()
    dirs = {"/".join(n.split("/")[:i]) for n in names for i in range(1, n.count("/") + 1)}
    return names, dirs


def exists(path, tree=None):
    """A file, folder or glob; or a prefix of one (tickets often say `docs/adr/0001` for `0001-*.md`)."""
    path = path.rstrip("/")
    if tree is not None:
        names, dirs = tree
        return (path in dirs or any(n == path or n.startswith(path) or fnmatch.fnmatch(n, path) for n in names))
    return os.path.exists(path) or bool(glob.glob(path)) or bool(glob.glob(glob.escape(path) + "*"))


def resolve(path, tree=None):
    """Where a named path is, or None: the path itself, a skill-relative doc, or a branch."""
    if exists(path, tree):
        return path
    for base in (".agents/skills/*/", ".github/skills/*/", ".migration/harness/", ".github/"):
        if tree is not None:
            names, _ = tree
            hit = next((n for n in names if fnmatch.fnmatch(n, base + path.lstrip("./"))), None)
        else:
            hit = next(iter(glob.glob(base + path.lstrip("./"))), None)
        if hit:
            return hit
    if is_branch(path):
        return f"branch {path}"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--text", help="ticket body (default: stdin)")
    ap.add_argument("--ignore", action="append", default=[], help="a named path the ticket asks you to create")
    ap.add_argument("--ref", help="check the paths in this commit's tree (e.g. origin/<base>), not the working tree")
    a = ap.parse_args(argv)
    text = a.text if a.text is not None else sys.stdin.read()
    tree = tree_paths(a.ref) if a.ref else None
    paths = [p for p in candidates(text) if p not in a.ignore and not any(p.startswith(i) for i in a.ignore)]
    found = {p: resolve(p, tree) for p in paths}
    scope = write_scope(text)
    to_create = [p for p in paths if not found[p] and in_scope(p, scope)]
    missing = [p for p in paths if not found[p] and p not in to_create]
    for p in paths:
        where = found[p]
        print(f"ok      {p}" + (f"  ({where})" if where and where != p else "") if where else
              f"create  {p}  (in the ticket's write scope, not there yet)" if p in to_create else f"MISSING {p}")
    print(f"{len(paths)} named path(s), {len(missing)} missing")
    if missing:
        print("If the ticket asks you to create a path, re-run with --ignore <path>. Otherwise stop and hand "
              "off: an input your ticket names is missing.")
    return 1 if missing else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
