#!/usr/bin/env python3
"""A PR that adds a target entry point must give it a slice (ADR-0094).

  check_entry_points.py --base origin/main [--root .]

The acceptance gates fail on target endpoints no slice owns (graph gate, ADR-0026), but they run only when a
slice is accepted. LI-03 added five About-page routes, every per-PR gate passed, and acceptance found them
unowned. This check runs on each PR: it builds an endpoints-only graph of the target with the profile's
deterministic enrichers and rule packs (`graph.enrich.target`; no LLM), at the PR's base and at its head, and applies the graph
gate's ownership rule. An endpoint the PR adds that no slice owns fails, with the fix: list it in a slice's
`entry_points.target` (or reach it from its `data_paths.target`). Endpoints that existed before the PR are the
acceptance gate's business, so an unrelated PR isn't held up by them.
"""
import argparse
import contextlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml", "jsonschema")
except ImportError:
    pass

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def enrichers(profile=".migration/profile.yaml"):
    import yaml
    try:
        doc = yaml.safe_load(pathlib.Path(profile).read_text(encoding="utf-8")) or {}
    except OSError:
        return []
    return list((((doc.get("graph") or {}).get("enrich") or {}).get("target")) or [])


def endpoint_graph(root, names):
    """{"nodes", "edges"} from the deterministic enrichers alone, over the tree at `root`."""
    import enrich_graph
    doc = {"nodes": [], "edges": []}
    g = enrich_graph.Graph(doc)
    for name in names:
        with contextlib.redirect_stdout(sys.stderr):
            res = pathlib.Path(root) / ".migration/graphs/target/resolutions.yaml"   # ADR-0102: recorded answers
            enrich_graph.run_enricher(g, root, name, res if res.is_file() else None)
    return doc


@contextlib.contextmanager
def tracked_copy():
    """The checkout's files as git sees them (tracked, plus untracked ones not ignored), without what a session
    keeps beside its code: a local session's venv lives in the clone, and its Django scanned as the target's
    (LI-AUDIT2 rerun: 51 "new" entry points, Django's own commands)."""
    d = pathlib.Path(tempfile.mkdtemp(prefix="afs-entry-head-"))
    files = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                           capture_output=True, text=True).stdout.split("\0")
    try:
        for f in filter(None, files):
            src = pathlib.Path(f)
            if src.is_file() and not src.is_symlink():
                (d / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, d / f)
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@contextlib.contextmanager
def worktree(ref):
    d = tempfile.mkdtemp(prefix="afs-entry-base-")
    r = subprocess.run(["git", "worktree", "add", "--detach", "-q", d, ref], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"check_entry_points: can't check out {ref}: {r.stderr.strip()}")
    try:
        yield pathlib.Path(d)
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", d], capture_output=True)


def entry_names(doc):
    import graph_gate
    return {(n["type"], n["name"]) for n in doc["nodes"] if n.get("type") in graph_gate.ENTRY_TYPES}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="the PR's base, e.g. origin/main")
    ap.add_argument("--root", default=".")
    a = ap.parse_args(argv)
    os.chdir(a.root)
    names = enrichers()
    if not names:
        print("entry points: the profile names no target enrichers (graph.enrich.target); skipped")
        return 0
    import graph_gate
    with tracked_copy() as head_dir:
        head = endpoint_graph(head_dir, names)
    with worktree(a.base) as base_dir:
        before = entry_names(endpoint_graph(base_dir, names))
    loose, _ = graph_gate.unowned(head["nodes"], head["edges"])     # the slices as this PR leaves them
    added = [n for n in loose if (n["type"], n["name"]) not in before]
    for n in added:
        print(f"::error file={n.get('filePath', '')}::{n['type']}={n['name']} is new in this PR and owned by no slice: "
              "list it in a slice's entry_points.target (.migration/slices/<slice>.yaml), or reach it from the "
              "slice's data_paths.target (ADR-0026, ADR-0094)")
    print(f"AFS-RESULT gate=entry-points enrichers={','.join(names)} unowned={len(loose)} added_unowned={len(added)}")
    return 1 if added else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
