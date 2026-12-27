#!/usr/bin/env python3
"""The code-graph gate for one side (ADR-0020): required types present, and every slice's anchors reach data.

Inputs, all in the target repo:
  .migration/graphs/<side>/full/knowledge-graph.json (+ domain-graph.json)   built and enriched by afs-understand
  .migration/profile.yaml   graph.require.<side>: {nodes: [...], edges: [...]}   (from the stack pack)
  .migration/slices/*.yaml  data_paths.<side>: [anchor, ...]   (written by the Planner; TYPE=NAME = exact match)
                            entry_points.target: [TYPE=NAME, ...]   target entry points the slice owns that
                            its data_paths don't reach (a frame, a health check, a seed command)

Data paths are directed (see check_graph.py): an anchor (a page, an endpoint, a view) must reach a table
the way the code really flows. On the target side a slice's data paths are enforced once its
implementation tickets are all done (`check_plan.unbuilt`); before that a missing path is a warning.

Ownership (target, ADR-0026): every target entry point (`endpoint` or `command` node) must belong to a
slice: reached by the flow from a slice's data_paths.target anchors, or listed in its entry_points.target.
An entry point no slice owns is a front door nobody approved (e.g. a framework's built-in admin left on by
a project template). At acceptance that fails the gate; otherwise it is a warning.

Usage:
  graph_gate.py --side source                  exit 1 on a failure; no graph yet = notice, exit 0
  graph_gate.py --side source --require-graph  also exit 1 when the graph is missing, or the profile requires
                                               nothing of it (Planner, setup)
  graph_gate.py --side target --acceptance-since origin/main
                                               when the change records an acceptance (auditor verdict:
                                               complete), check that its acceptance run gated a target
                                               graph built for its commit (ADR-0035)
  graph_gate.py --side target --enforce-ownership   the acceptance run's own gate: unowned entry points fail
AFS_GRAPH_TARGET_DIR (set by afs-acceptance) points the target side at the acceptance run's own build.
Edges an LLM resolution added (`provisional: true`, ADR-0102) don't count until it's confirmed.
Writes a Markdown report to stdout, then `AFS-RESULT gate=graph side=<side> verdict=<pass|fail> …`.
"""
import argparse
import collections
import json
import os
import pathlib
import re
import sys

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml", "jsonschema")
except ImportError:
    pass
import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True       # installed harness files are drift-checked (check_installed.py)
sys.path.insert(0, str(HERE))
import check_graph  # noqa: E402
import check_graph_fresh  # noqa: E402
import check_plan  # noqa: E402


def load_graph(side, graph=None):
    env = os.environ.get("AFS_GRAPH_TARGET_DIR") if side == "target" else None
    folder = pathlib.Path(graph or env or pathlib.Path(".migration/graphs") / side / "full")   # ADR-0035, ADR-0095
    kg = folder / "knowledge-graph.json"
    if not kg.is_file():
        return None
    nodes, edges = [], []
    for name in ("knowledge-graph.json", "domain-graph.json"):
        p = folder / name
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            nodes += d.get("nodes", [])
            edges += [e for e in d.get("edges", []) if not e.get("provisional")]   # ADR-0102: until confirmed
    return nodes, edges


def anchors(side, key="data_paths"):
    out = []
    for spec in sorted(pathlib.Path(".migration/slices").glob("*.y*ml")):
        doc = yaml.safe_load(spec.read_text(encoding="utf-8")) or {}
        for a in (doc.get(key) or {}).get(side) or []:
            out.append((spec.stem, str(a)))
    return out


ENTRY_TYPES = ("endpoint", "command")


def built_without(side, graph, profile):
    """ADR-0103: the profile's enrichers for this side that the committed graph was not built with. A re-pin that
    adds a stack pack names new enrichers before the graph can be rebuilt (the build runs on the base branch,
    after merge), so the graph lacks what they find. [] when the graph doesn't record its enrichers."""
    env = os.environ.get("AFS_GRAPH_TARGET_DIR") if side == "target" else None
    kg = pathlib.Path(graph or env or pathlib.Path(".migration/graphs") / side / "full") / "knowledge-graph.json"
    try:
        rec = (json.loads(kg.read_text(encoding="utf-8")).get("project") or {}).get("afsEnrichment")
    except (OSError, ValueError):
        return []
    if not isinstance(rec, dict):
        return []
    used = set(rec.get("enrichers") or [])
    return [n for n in (((profile.get("graph") or {}).get("enrich") or {}).get(side) or []) if n not in used]


def unowned(nodes, edges):
    """Target entry points no slice owns, and listed entry points that match nothing. Like data paths, a
    slice's entry points exist only once its code is merged: a slice still being built isn't held to them."""
    starts = [i for _, a in anchors("target") for i in check_graph.anchor_nodes(a, nodes)]
    owned = check_graph.reachable(starts, edges)
    stale = []
    building = check_plan.unbuilt(".migration")
    for slice_name, a in anchors("target", "entry_points"):
        hits = check_graph.anchor_nodes(a, nodes)
        owned |= set(hits)
        if not hits and not building.get(slice_name):
            stale.append(f"slice {slice_name}: entry_points.target `{a}` matches no node")
    entries = sorted((n for n in nodes if n.get("type") in ENTRY_TYPES), key=lambda n: (n["type"], n["name"]))
    owned_entries = [n for n in entries if n["id"] in owned]
    prefixes = route_prefixes()
    return [n for n in entries if n["id"] not in owned and not prefix_alias(n, owned_entries, prefixes)], stale


def route_prefixes(root="."):
    """The route prefixes the target's Azure Functions hosts declare (host.json), or none for other stacks."""
    import graph_rules
    return graph_rules.functions_route_prefixes(root)


def _method_path(name):
    """(method, path) with the path always starting with `/`: a model-built graph names a route `GET books` as
    readily as `GET /books` (M7 run 52006156945)."""
    m = re.fullmatch(r"([A-Z]+)\s+(\S+)", str(name or "").strip())
    method, path = (m[1], m[2]) if m else (None, str(name or "").strip())
    if path and not path.startswith("/") and re.match(r"[\w{]", path):
        path = "/" + path
    return method, path


def prefix_alias(node, owned_entries, prefixes=None):
    """An owned endpoint this node merely restates without the host's route prefix: the same file and method, and
    a path that is the owned one minus one leading segment (M7: a rebuild of the generated target graph, on an
    unchanged tree, added `POST /books` beside the owned `POST /api/books` from the same Functions file — Azure
    Functions' default `api/` prefix — and the ownership gate failed on five phantoms)."""
    if node.get("type") != "endpoint" or not node.get("filePath"):
        return None
    method, path = _method_path(node.get("name"))
    if not path.startswith("/"):
        return None
    for other in owned_entries:
        if other.get("type") != "endpoint" or other.get("filePath") != node.get("filePath"):
            continue
        m2, p2 = _method_path(other.get("name"))
        # only the host's own route prefix (host.json; none for a stack without one), so a real `GET /books` beside
        # an owned `GET /v2/books` stays unowned (WSL review of #412)
        lead = "|".join(re.escape(p) for p in (prefixes or ()) if p)
        if m2 == method and lead and re.fullmatch(rf"/(?:{lead}){re.escape(path)}", p2):
            return other
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--side", choices=["source", "target"], required=True)
    ap.add_argument("--require-graph", action="store_true")
    ap.add_argument("--acceptance-since", metavar="REF")
    ap.add_argument("--enforce-ownership", action="store_true",
                    help="an entry point no slice owns fails (as at acceptance); the acceptance run uses this")
    ap.add_argument("--graph", metavar="DIR", help="gate this graph folder instead of .migration/graphs/<side>/full, "
                    "e.g. a local build in .afs-graphs/<side>/full (ADR-0095)")
    ap.add_argument("--built-without", action="store_true",
                    help="print the profile's enrichers for this side that the graph wasn't built with, space-separated, "
                    "and exit 0 (ADR-0103: the understand workflow builds the graph when this is not empty)")
    a = ap.parse_args(argv)
    ci = "GITHUB_ACTIONS" in os.environ
    if a.built_without:
        prof = yaml.safe_load(pathlib.Path(".migration/profile.yaml").read_text(encoding="utf-8")) or {}
        print(" ".join(built_without(a.side, a.graph, prof)))
        return 0
    if a.acceptance_since and not check_graph_fresh.accepting(a.acceptance_since):
        print(f"graph gate ({a.side}): not an acceptance; skipped")
        return 0
    if a.acceptance_since and a.side == "target":
        # ADR-0035: the target gate ran in the acceptance run, on a graph built for that commit; CI checks the
        # binding, not the committed reference graph.
        problems = check_graph_fresh.binding_problems(a.acceptance_since)
        for p in problems:
            print(f"::error::graph gate (target): {p}" if ci else f"graph gate (target): {p}", file=sys.stderr)
        print(f"AFS-RESULT gate=graph side=target verdict={'fail' if problems else 'pass'} mode=acceptance-run")
        return 1 if problems else 0
    loaded = load_graph(a.side, a.graph)
    if loaded is None:
        msg = f"{a.graph or f'.migration/graphs/{a.side}/full'}: no graph; build it with afs-understand --side {a.side}"
        if a.require_graph or a.acceptance_since:
            print(f"::error::{msg}" if ci else msg, file=sys.stderr)
            print(f"AFS-RESULT gate=graph side={a.side} verdict=fail failures=1 reason=no-graph")
            return 1
        print(f"::notice::{msg}" if ci else f"notice: {msg}")
        return 0
    nodes, edges = loaded
    profile = yaml.safe_load(pathlib.Path(".migration/profile.yaml").read_text(encoding="utf-8")) or {}
    req = ((profile.get("graph") or {}).get("require") or {}).get(a.side) or {}
    ntypes = collections.Counter(n.get("type") for n in nodes)
    etypes = collections.Counter(e.get("type") for e in edges)
    by_id = {n["id"]: n for n in nodes}
    failures, out = [], [f"# Graph gate: {a.side}\n", f"- {len(nodes)} nodes, {len(edges)} edges"]
    enriched = sum(1 for e in edges if str(e.get("description", "")).startswith("afs-enriched"))
    out.append(f"- Edges added by harness enrichers: {enriched}\n")
    out.append("## Required types (profile graph.require)\n")
    for t in req.get("nodes") or []:
        out.append(f"- node `{t}`: {ntypes.get(t, 0)}")
        if not ntypes.get(t):
            failures.append(f"required node type `{t}` is absent")
    for t in req.get("edges") or []:
        out.append(f"- edge `{t}`: {etypes.get(t, 0)}")
        if not etypes.get(t):
            failures.append(f"required edge type `{t}` is absent")
    warnings = []
    missing = built_without(a.side, a.graph, profile)
    if missing:
        # ADR-0103: judge what the graph must hold only on a graph built with the profile's enrichers. On a PR
        # that adds them, say so and name the rebuild; acceptance and --require-graph still fail.
        msg = (f"the {a.side} graph was built without {', '.join(missing)} (profile graph.enrich.{a.side}): it "
               f"rebuilds after merge (AFS understand, side {a.side}); until then it can't show what they find")
        out.append(f"- stale: built without {', '.join(missing)}")
        if a.require_graph or a.acceptance_since:
            failures.append(msg)
        else:
            warnings.append(msg + (f"; not enforced here: {'; '.join(failures)}" if failures else ""))
            failures = []
    if not (req.get("nodes") or req.get("edges")):
        # M7: a new stack's graph had no endpoints and no tables, and this gate passed it, requiring nothing
        msg = (f"the profile requires nothing of the {a.side} graph (graph.require.{a.side}): no stack pack gives this "
               "side graph rules yet, so the graph has no routes or data links to check (a stack-pack gap, ADR-0101)")
        (failures if a.require_graph else warnings).append(msg)
    out.append("\n## Data paths (slice specs data_paths)\n")
    found = anchors(a.side)
    if not found:
        out.append("- none declared")
    # Target: a slice's planned entry points exist only once its code is merged. Until then its data paths
    # are reported, not enforced (pilot: booking's URLs were unwired while data migration was accepted).
    building = check_plan.unbuilt(".migration") if a.side == "target" else {}
    for slice_name, anchor in found:
        line = check_graph.data_path(anchor, nodes, edges, by_id)
        pending = building.get(slice_name)
        out.append(f"- `{slice_name}` **{anchor}**: {line}" + (f" _(not built yet: {', '.join(pending)} open)_"
                                                                 if pending else ""))
        if line.startswith("**NO PATH**") or line.startswith("no matching node"):
            msg = f"slice {slice_name}: data path from `{anchor}`: {line}"
            if pending:
                warnings.append(f"{msg} (not enforced: {', '.join(pending)} still open)")
            else:
                failures.append(msg)
    loose_n = 0
    if a.side == "target":
        out.append("\n## Entry points owned by a slice (ADR-0026)\n")
        loose, stale = unowned(nodes, edges)
        import adoption                       # ADR-0112: inventoried at adoption and not yet verified by a slice
        baseline = adoption.load()
        adopted = [n for n in loose if adoption.is_adopted_entry(n, baseline)]
        loose = [n for n in loose if n not in adopted]
        for n in adopted:
            warnings.append(f"{n['type']}={n['name']} ({n.get('filePath', '?')}) is adopted, unverified: inventoried "
                            "at adoption (ADR-0112) and owned by no slice yet; an adoption slice verifies it")
        if adopted:
            out.append(f"- {len(adopted)} adopted, unverified (ADR-0112): warnings until an adoption slice owns them")
        loose_n = len(loose) + len(stale)
        owned_n = sum(1 for n in nodes if n.get("type") in ENTRY_TYPES) - len(loose) - len(adopted)
        out.append(f"- {owned_n} owned, {len(loose)} not owned")
        problems = [f"{n['type']}={n['name']} ({n.get('filePath', '?')}) is owned by no slice: reach it from a "
                    "slice's data_paths.target or list it in its entry_points.target, or remove it" for n in loose]
        problems += stale
        for p in problems:
            out.append(f"  - {p}")
        (failures if a.acceptance_since or a.enforce_ownership else warnings).extend(problems)
    # Every entry point, for review: which pages/endpoints reach data at all
    entries = [n for n in nodes if n.get("type") in ("page", "endpoint", "screen")]
    reach = [n for n in entries if not check_graph.data_path(f"{n['type']}={n['name']}", nodes, edges, by_id)
             .startswith(("**NO PATH**", "no matching"))]
    out.append(f"\n## Entry points reaching data (for review)\n\n- {len(reach)} of {len(entries)} pages/endpoints")
    if not entries and not missing and any(n.get("type") == "file" for n in nodes):
        warnings.append(f"the {a.side} graph has code but no page or endpoint: nothing shows the app's front doors "
                        "(a missing graph rule pack, ADR-0101)")
    for n in entries:
        if n not in reach:
            out.append(f"  - no path: {n['type']} `{n['name']}`")
    out.append("\n## Gate\n")
    if failures:
        out.append("\n".join(f"- FAIL: {f}" for f in failures))
    elif a.side == "target" and not (a.acceptance_since or a.enforce_ownership) and loose_n:
        # M7: this report said PASS while the acceptance step, which enforces ownership, failed on the same graph
        out.append(f"- PASS (ownership not enforced here: {loose_n} unowned entry point(s) are warnings; acceptance "
                   "runs with --enforce-ownership and fails on them)")
    else:
        out.append("- PASS")
    print("\n".join(out))
    for f in failures:
        print(f"::error::graph gate ({a.side}): {f}" if ci else f"graph gate ({a.side}): {f}", file=sys.stderr)
    for w in warnings:
        print(f"::warning::graph gate ({a.side}): {w}" if ci else f"graph gate ({a.side}) warning: {w}", file=sys.stderr)
    verdict = "fail" if failures else "pass"
    print(f"\nAFS-RESULT gate=graph side={a.side} verdict={verdict} failures={len(failures)} "
          f"entry_points={len(entries)} reaching_data={len(reach)} enriched_edges={enriched}")
    return 1 if failures else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
