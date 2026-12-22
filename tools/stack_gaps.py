#!/usr/bin/env python3
"""The stack gap report (ADR-0101): what the selected stack packs leave uncovered, from the profile and the graph.

  stack_gaps.py --side source [--graph .migration/graphs/source/full] [--profile .migration/profile.yaml]
                [--out .migration/evidence/stack-gaps-source.yaml] [--strict]

Bootstrap already refuses a declared stack no pack matches or covers, unless the checklist names it (ADR-0100).
This report adds what only the built graph shows, so the onboarding flow knows what to draft and the operator
what is missing:

- **unmatched stacks:** declared stacks no selected pack matches or covers (the same rule as bootstrap);
- **languages:** for each language the graph's files are in (by extension), whether the harness can enrich it
  (a pack's graph rules or enricher on this side), check its layering (check_layers.py), mutate it
  (afs-mutation; target only) and check its runtime (check_runtime.py; target only);
- **entry points that reach no data:** endpoints, pages and commands with no path to a table, queue or file;
  each one is either a missing rule or an entry point that really touches no data (ADR-0020);
- **provisional links:** edges an unconfirmed LLM resolution added (ADR-0102), which the graph gate ignores.

Writes Markdown to stdout, the same findings as YAML with --out (the onboarding skill reads it), then
`AFS-RESULT gate=stack-gaps side=<side> gaps=<n> …`. A report: exit 0 unless --strict and gaps were found.
"""
import argparse
import collections
import json
import pathlib
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# file extension -> language name, as check_layers / afs-mutation / check_runtime name them
LANGUAGES = {".py": "python", ".cs": "csharp", ".java": "java", ".js": "javascript", ".ts": "typescript",
             ".vb": "vbnet", ".fs": "fsharp", ".go": "go", ".rb": "ruby", ".php": "php", ".kt": "kotlin"}
RUNTIME_OF = {"python": "python", "csharp": "dotnet", "fsharp": "dotnet", "vbnet": "dotnet", "java": "java",
              "kotlin": "java", "javascript": "node", "typescript": "node"}
ENTRY_TYPES = {"endpoint", "page", "command"}


def load_graph(folder):
    nodes, edges = [], []
    for name in ("knowledge-graph.json", "domain-graph.json"):
        p = pathlib.Path(folder) / name
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            nodes += d.get("nodes", [])
            edges += d.get("edges", [])
    return nodes, edges


def capabilities(side, packs):
    """What the harness can do per language on this side."""
    import check_layers
    import check_runtime
    mutation = {"python", "csharp"}                      # afs-mutation: mutmut, Stryker.NET (ADR-0100)
    enrich = {name for p in packs for name in (p.get("graph") or {}).get("enrich", {}).get(side, [])
              if side in (p.get("_sides") or [])}
    layering = set(check_layers.LANGUAGES.values())
    runtimes = set(check_runtime.RUNTIMES)
    return enrich, mutation, layering, runtimes


def report(side, profile, graph_dir, stacks_dir=None):
    import check_graph
    import stack_packs
    packs, unmatched = stack_packs.select_packs(profile, stacks_dir)
    nodes, edges = load_graph(graph_dir)
    findings = {"side": side, "packs": [p["stack"] for p in packs], "unmatched_stacks": unmatched.get(side, []),
                "languages": [], "entry_points_without_data": [], "provisional_edges": 0}
    enrich, mutation, layering, runtimes = capabilities(side, packs)
    counts = collections.Counter(LANGUAGES.get(pathlib.PurePosixPath(n.get("filePath") or "").suffix.lower())
                                 for n in nodes if n.get("type") == "file")
    counts.pop(None, None)
    for lang, files in counts.most_common():
        row = {"language": lang, "files": files, "graph_rules": bool(enrich), "layering": lang in layering}
        if side == "target":
            row["mutation"] = lang in mutation
            row["runtime"] = RUNTIME_OF.get(lang) in runtimes
        row["gaps"] = [k for k, v in row.items() if v is False]
        findings["languages"].append(row)
    usable = [e for e in edges if not e.get("provisional")]
    findings["provisional_edges"] = len(edges) - len(usable)
    by_id = {n["id"]: n for n in nodes}
    for n in sorted((n for n in nodes if n.get("type") in ENTRY_TYPES), key=lambda n: n["id"]):
        found = check_graph.data_path(f"{n['type']}={n['name']}", nodes, usable, by_id)
        if found.startswith(("no ", "**NO PATH**")):
            findings["entry_points_without_data"].append({"id": n["id"], "name": n["name"], "type": n["type"],
                                                         "file": n.get("filePath")})
    findings["gaps"] = (len(findings["unmatched_stacks"]) + sum(len(r["gaps"]) for r in findings["languages"])
                        + len(findings["entry_points_without_data"]))
    return findings


def markdown(f):
    out = [f"# Stack gaps: {f['side']}", "", f"- Stack packs selected: {', '.join(f['packs']) or 'none'}",
           f"- Declared stacks no pack matches or covers: {', '.join(f['unmatched_stacks']) or 'none'}", ""]
    if f["languages"]:
        cols = [k for k in f["languages"][0] if k not in ("language", "files", "gaps")]
        out += ["| Language | Files | " + " | ".join(cols) + " |", "|---|---|" + "---|" * len(cols)]
        for r in f["languages"]:
            out.append(f"| {r['language']} | {r['files']} | " + " | ".join("yes" if r[c] else "**no**" for c in cols)
                       + " |")
        out.append("")
    eps = f["entry_points_without_data"]
    out.append(f"## Entry points that reach no data: {len(eps)}")
    out += [f"- {e['type']} `{e['name']}` ({e['file']})" for e in eps[:50]] + ([f"- … and {len(eps) - 50} more"]
                                                                              if len(eps) > 50 else [])
    out += ["", "Each one is a missing graph rule (the onboarding flow drafts it, ADR-0101) or an entry point that "
            "touches no data.", "", f"- Provisional links (unconfirmed LLM resolutions, ADR-0102): "
            f"{f['provisional_edges']}"]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--side", choices=["source", "target"], required=True)
    ap.add_argument("--graph", help="the graph folder (default .migration/graphs/<side>/full)")
    ap.add_argument("--profile", default=".migration/profile.yaml")
    ap.add_argument("--stacks", help="the stack packs folder (default: the harness's stacks/)")
    ap.add_argument("--out", help="also write the findings as YAML here")
    ap.add_argument("--strict", action="store_true", help="exit 1 when there are gaps")
    a = ap.parse_args(argv)
    profile = yaml.safe_load(pathlib.Path(a.profile).read_text(encoding="utf-8")) or {}
    graph = pathlib.Path(a.graph or pathlib.Path(".migration/graphs") / a.side / "full")
    if not (graph / "knowledge-graph.json").is_file():
        print(f"stack_gaps: no graph at {graph}; build it first (afs-understand --side {a.side})", file=sys.stderr)
        return 2
    f = report(a.side, profile, graph, a.stacks)
    print(markdown(f))
    if a.out:
        pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(a.out).write_text(yaml.safe_dump(f, sort_keys=False), encoding="utf-8")
    print(f"AFS-RESULT gate=stack-gaps side={a.side} gaps={f['gaps']} unmatched={len(f['unmatched_stacks'])} "
          f"entry_points_without_data={len(f['entry_points_without_data'])} provisional_edges={f['provisional_edges']}")
    return 1 if a.strict and f["gaps"] else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
