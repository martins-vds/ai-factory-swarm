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
- **no entry points at all:** code but no page, endpoint or command is a missing rule pack, not an app
  without front doors (the M7 stand-in's first source graph: 75 nodes, zero endpoints, zero tables);
- **entry points that reach no data:** endpoints, pages and commands with no path to a table, queue or file;
  each one is either a missing rule or an entry point that really touches no data (ADR-0020);
- **provisional links:** edges an unconfirmed LLM resolution added (ADR-0102), which the graph gate ignores;
- **recall against the recordings** (`--recordings`, default `.migration/characterization/<side>` when it exists):
  every distinct request the recorded legacy exchanges make (ADR-0067) must reach an endpoint in the graph, and
  that endpoint must reach data. A recorded request with no endpoint, or with no data behind it, is a miss the
  rules can't argue with: the legacy app was seen doing it (ADR-0101's proof the agent didn't write).

Writes Markdown to stdout, the same findings as YAML with --out (the onboarding skill reads it), then
`AFS-RESULT gate=stack-gaps side=<side> gaps=<n> …`. A report: exit 0 unless --strict and gaps were found.
"""
import argparse
import collections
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


def report(side, profile, graph_dir, stacks_dir=None, recordings_dir=None):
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
    entries = [n for n in nodes if n.get("type") in ENTRY_TYPES]
    findings["entry_points"] = len(entries)
    findings["no_entry_points"] = not entries and sum(counts.values()) > 0
    findings["recall"] = recall(recordings_dir, nodes, usable, by_id) if recordings_dir else None
    findings["gaps"] = (len(findings["unmatched_stacks"]) + sum(len(r["gaps"]) for r in findings["languages"])
                        + len(findings["entry_points_without_data"]) + int(findings["no_entry_points"])
                        + len((findings["recall"] or {}).get("misses") or []))
    return findings


def recorded_requests(folder):
    """{(METHOD, path)}: the requests the recorded legacy exchanges make (ADR-0067), query strings dropped."""
    import check_recordings
    out = {}
    for f in sorted(pathlib.Path(folder).rglob("*.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for key, ex in check_recordings.exchanges(doc).items():
            req = ex.get("request") or {}
            if isinstance(req, dict) and req.get("path") and req.get("method"):
                path = str(req["path"]).split("?", 1)[0].split("#", 1)[0]
                out.setdefault((str(req["method"]).upper(), path), f"{f.name}#{'/'.join(key)}")
    return out


def recall(folder, nodes, edges, by_id):
    import check_graph
    import enrich_graph
    eps = enrich_graph.endpoint_index(types_only(nodes))
    reqs = recorded_requests(folder)
    misses, hits = [], 0
    for (verb, path), where in sorted(reqs.items()):
        found = enrich_graph.match_endpoints(path, verb, eps)
        if not found:
            misses.append({"request": f"{verb} {path}", "recording": where, "why": "no endpoint in the graph"})
            continue
        if all(check_graph.data_path(f"{by_id[e]['type']}={by_id[e]['name']}", nodes, edges, by_id)
               .startswith(("no ", "**NO PATH**")) for e in found):
            misses.append({"request": f"{verb} {path}", "recording": where, "why": "its endpoint reaches no data"})
            continue
        hits += 1
    return {"recorded_requests": len(reqs), "reaching_data": hits, "misses": misses}


def types_only(nodes):
    """A stand-in for enrich_graph.Graph, enough for endpoint_index."""
    class G:
        pass
    g = G()
    g.nodes = {n["id"]: n for n in nodes}
    return g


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
    if f.get("no_entry_points"):
        out += ["## No entry points", "", "The graph has code but no page, endpoint or command: nothing shows the "
                "app's front doors. That is a missing graph rule pack, not an app without entry points.", ""]
    out.append(f"## Entry points that reach no data: {len(eps)} of {f.get('entry_points', 0)}")
    out += [f"- {e['type']} `{e['name']}` ({e['file']})" for e in eps[:50]] + ([f"- … and {len(eps) - 50} more"]
                                                                              if len(eps) > 50 else [])
    out += ["", "Each one is a missing graph rule (the onboarding flow drafts it, ADR-0101) or an entry point that "
            "touches no data.", "", f"- Provisional links (unconfirmed LLM resolutions, ADR-0102): "
            f"{f['provisional_edges']}"]
    r = f.get("recall")
    if r is not None:
        out += ["", f"## Recall against the recorded exchanges: {r['reaching_data']} of {r['recorded_requests']} "
                "requests reach data"]
        out += [f"- `{m['request']}` ({m['recording']}): {m['why']}" for m in r["misses"][:50]]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--side", choices=["source", "target"], required=True)
    ap.add_argument("--graph", help="the graph folder (default .migration/graphs/<side>/full)")
    ap.add_argument("--profile", default=".migration/profile.yaml")
    ap.add_argument("--stacks", help="the stack packs folder (default: the harness's stacks/)")
    ap.add_argument("--out", help="also write the findings as YAML here")
    ap.add_argument("--strict", action="store_true", help="exit 1 when there are gaps")
    ap.add_argument("--recordings", help="recorded legacy exchanges to measure recall against (default "
                    ".migration/characterization/<side> when it exists; `none` to skip)")
    a = ap.parse_args(argv)
    profile = yaml.safe_load(pathlib.Path(a.profile).read_text(encoding="utf-8")) or {}
    graph = pathlib.Path(a.graph or pathlib.Path(".migration/graphs") / a.side / "full")
    if not (graph / "knowledge-graph.json").is_file():
        print(f"stack_gaps: no graph at {graph}; build it first (afs-understand --side {a.side})", file=sys.stderr)
        return 2
    rec = a.recordings if a.recordings != "none" else None
    if a.recordings is None and pathlib.Path(".migration/characterization", a.side).is_dir():
        rec = pathlib.Path(".migration/characterization", a.side)
    f = report(a.side, profile, graph, a.stacks, rec)
    print(markdown(f))
    if a.out:
        pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(a.out).write_text(yaml.safe_dump(f, sort_keys=False), encoding="utf-8")
    print(f"AFS-RESULT gate=stack-gaps side={a.side} gaps={f['gaps']} unmatched={len(f['unmatched_stacks'])} "
          f"entry_points_without_data={len(f['entry_points_without_data'])} provisional_edges={f['provisional_edges']}"
          + (f" recall={f['recall']['reaching_data']}/{f['recall']['recorded_requests']}" if f.get("recall") else ""))
    return 1 if a.strict and f["gaps"] else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
