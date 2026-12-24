#!/usr/bin/env python3
"""Draft and check a new stack pack (ADR-0101), in a clone of the harness repository.

  stack_onboard.py draft --name azure-functions --layer framework --side target --matches 'azure-functions-*' \
                         [--language c_sharp] [--files '**/*.cs'] [--gaps stack-gaps-target.yaml]
  stack_onboard.py check [--name azure-functions] [--write]

`draft` writes the three files a pack PR holds, as skeletons for the onboarding agent to fill
(skills/afs-stack-onboarding):
  stacks/<name>.json                   the pack: layer, sides, matches, covers, graph enrich/require, skills
  tools/rules/<name>.yaml              its graph rule pack (graph_rules.py), when it has graph rules
  tests/fixtures/stacks/<name>/        golden fixtures: source/ (small code the rules must understand),
                                       expected.yaml (the nodes and edges they must produce, exactly) and, for
                                       ask rules, resolutions.yaml (recorded answers the check replays)
It never overwrites a file. With --gaps (stack_gaps.py's YAML) the fixture README lists the entry points that
reached no data, as the cases the rules must cover.

`check --drill` also takes each rule out in turn: the fixtures must notice, or that rule is unpinned (ADR-0101's
drill). `check` runs each pack's rule pack over its fixtures' source/ and compares the result with expected.yaml:
nodes by type and name, edges by type and the names of their ends. Harness CI runs it for every pack
(tests/test_stack_onboard.py), so a pack's rules can't drift from what was reviewed. `--write` records the
current result as expected.yaml, for the drafting agent; the reviewer reads that diff like any other.
Exit 1 when a pack's output differs from its fixtures.
"""
import argparse
import json
import pathlib
import sys

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml")
except ImportError:
    pass
import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

REQUIRE = {"source": {"nodes": ["table", "endpoint"], "edges": ["reads_from", "writes_to", "routes", "calls"]},
           "target": {"nodes": ["table", "endpoint"], "edges": ["reads_from", "writes_to", "routes", "calls"]}}


def write_new(path, text, made):
    path = pathlib.Path(path)
    if path.exists():
        print(f"stack_onboard: {path} exists; left as it is")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    made.append(str(path.relative_to(ROOT) if ROOT in path.resolve().parents else path))


def draft(a, root=ROOT):
    made = []
    sides = [a.side] if a.side != "both" else ["source", "target"]
    pack = {"lockVersion": 1, "pinnedOn": "", "stack": a.name, "layer": a.layer,
            "notes": f"Drafted by the onboarding flow (ADR-0101) from the gap report; review before merging.",
            "matches": {s: a.matches for s in sides}, "covers": [], "sources": {}, "skills": []}
    if a.language:
        pack["graph"] = {"notes": "ADR-0020: copy into profile.graph (enrich, require) for each side this pack "
                         "serves; bootstrap checks it.", "enrich": {s: [a.name] for s in sides},
                         "require": {s: REQUIRE[s] for s in sides}}
    write_new(root / "stacks" / f"{a.name}.json", json.dumps(pack, indent=2) + "\n", made)
    if a.language:
        rules = (f"# Graph rule pack for {a.name} (ADR-0101): tree-sitter queries plus what each match adds.\n"
                 "# Format and templates: tools/graph_rules.py. Try it: graph_rules.py <this file> --root <source>.\n"
                 f"enricher: {a.name}\nlanguage: {a.language}\nfiles: [{json.dumps(a.files)}]\nrules: []\n")
        write_new(root / "tools/rules" / f"{a.name}.yaml", rules, made)
        fx = root / "tests/fixtures/stacks" / a.name
        cases = []
        if a.gaps:
            g = yaml.safe_load(pathlib.Path(a.gaps).read_text(encoding="utf-8")) or {}
            cases = [f"- {e['type']} `{e['name']}` ({e.get('file')})" for e in g.get("entry_points_without_data") or []]
        write_new(fx / "README.md",
                  f"# Golden fixtures: {a.name}\n\nSmall code in `source/` that the `{a.name}` rule pack must "
                  "understand, and the nodes and edges it must produce in `expected.yaml` (ADR-0101). The code is "
                  "written for these fixtures, or cut from a source whose license allows it: never from private "
                  "customer code.\n\n## Cases from the gap report\n\n" + ("\n".join(cases) or "- none given") + "\n",
                  made)
        write_new(fx / "expected.yaml", yaml.safe_dump({"pack": a.name, "nodes": [], "edges": []}, sort_keys=False),
                  made)
        (fx / "source").mkdir(parents=True, exist_ok=True)
    for m in made:
        print(f"drafted {m}")
    return 0


def run_pack(name, root=ROOT):
    """(nodes, edges) the pack's rules produce on its fixtures, by type and name."""
    import enrich_graph
    import graph_rules
    g = enrich_graph.Graph({"nodes": [], "edges": []})
    fx = root / "tests/fixtures/stacks" / name
    res = fx / "resolutions.yaml"           # recorded answers for the pack's ask rules (ADR-0102), replayed
    graph_rules.enrich(g, fx / "source", root / "tools/rules" / f"{name}.yaml", res if res.is_file() else None)
    names = {n["id"]: f"{n['type']}:{n['name']}" for n in g.doc["nodes"]}
    nodes = sorted({(n["type"], n["name"]) for n in g.doc["nodes"] if n["type"] not in ("method", "class")})
    edges = sorted({(e["type"], names.get(e["source"], e["source"]), names.get(e["target"], e["target"]))
                    for e in g.doc["edges"]})
    return nodes, edges


def expected_of(name, root=ROOT):
    doc = yaml.safe_load((root / "tests/fixtures/stacks" / name / "expected.yaml").read_text(encoding="utf-8")) or {}
    nodes = sorted({(n["type"], n["name"]) for n in doc.get("nodes") or []})
    edges = sorted({(e["type"], e["from"], e["to"]) for e in doc.get("edges") or []})
    return nodes, edges


def check(names, write=False, root=ROOT):
    failures = 0
    for name in names:
        got = run_pack(name, root)
        if write:
            doc = {"pack": name, "nodes": [{"type": t, "name": n} for t, n in got[0]],
                   "edges": [{"type": t, "from": f, "to": to} for t, f, to in got[1]]}
            (root / "tests/fixtures/stacks" / name / "expected.yaml").write_text(
                yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
            print(f"{name}: recorded {len(got[0])} node(s), {len(got[1])} edge(s)")
            continue
        want = expected_of(name, root)
        missing = [x for part in (0, 1) for x in want[part] if x not in got[part]]
        extra = [x for part in (0, 1) for x in got[part] if x not in want[part]]
        if missing or extra:
            failures += 1
            print(f"{name}: FAILED")
            for x in missing:
                print(f"  missing: {x}")
            for x in extra:
                print(f"  unexpected: {x}")
        else:
            print(f"{name}: ok ({len(got[0])} node(s), {len(got[1])} edge(s))")
    return failures


def drill(name, root=ROOT):
    """Every rule must matter: with one rule taken out, the pack's output must differ from its fixtures. A rule
    no fixture exercises could break, or match nothing on any project, unseen. Returns the rules nothing pins."""
    import tempfile
    pack_path = root / "tools/rules" / f"{name}.yaml"
    doc = yaml.safe_load(pack_path.read_text(encoding="utf-8"))
    want = expected_of(name, root)
    loose = []
    for i, rule in enumerate(doc["rules"]):
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            (tmp / "tools/rules").mkdir(parents=True)
            (tmp / "tests/fixtures/stacks").mkdir(parents=True)
            (tmp / "tests/fixtures/stacks" / name).symlink_to(root / "tests/fixtures/stacks" / name)
            (tmp / "tools/rules" / f"{name}.yaml").write_text(
                yaml.safe_dump(dict(doc, rules=doc["rules"][:i] + doc["rules"][i + 1:]), sort_keys=False),
                encoding="utf-8")
            if run_pack(name, tmp) == want:
                loose.append(rule["id"])
    return loose


def packs_with_fixtures(root=ROOT):
    base = root / "tests/fixtures/stacks"
    return sorted(d.name for d in base.iterdir() if (d / "expected.yaml").is_file()) if base.is_dir() else []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft")
    d.add_argument("--name", required=True)
    d.add_argument("--layer", choices=["language", "framework", "bridge"], required=True)
    d.add_argument("--side", choices=["source", "target", "both"], required=True)
    d.add_argument("--matches", action="append", required=True, help="a declared-stack pattern; repeat")
    d.add_argument("--language", help="a tree-sitter grammar (c_sharp, java, python): the pack gets graph rules")
    d.add_argument("--files", default="**/*")
    d.add_argument("--gaps", help="stack_gaps.py's YAML for the side: its data-less entry points become cases")
    c = sub.add_parser("check")
    c.add_argument("--name", action="append")
    c.add_argument("--write", action="store_true")
    c.add_argument("--drill", action="store_true", help="also take each rule out in turn: the fixtures must notice")
    a = ap.parse_args(argv)
    if a.cmd == "draft":
        return draft(a)
    names = a.name or packs_with_fixtures()
    failures = check(names, a.write)
    if a.drill and not a.write:
        for name in names:
            for rule in drill(name):
                failures += 1
                print(f"{name}: rule {rule} changes nothing the fixtures check: add a fixture case it must produce")
    print(f"AFS-RESULT gate=stack-fixtures packs={len(names)} failed={failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
