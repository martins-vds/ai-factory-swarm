#!/usr/bin/env python3
"""Align the domain graph's flow entry points with the knowledge graph's endpoint names (M7).

  align_domain.py KNOWLEDGE_GRAPH DOMAIN_GRAPH

The domain graph comes from Understand Anything's LLM-driven `understand-domain` step, so a flow's
`domainMeta.entryPoint` is the model's label for the route. On the .NET stand-in it wrote `GET /books` and
`GET /books/{id}` for functions served at `/api/books` and `/api/books/{id:int}`, and the Auditor flagged the
mismatch (stand-in #58). The knowledge graph's endpoints come from the deterministic rule packs, so they are
authoritative for routes.

For each flow whose entry point reads like a route (`VERB /path`, or `/path`), this finds the knowledge graph's
endpoint with the same verb and the same path, ignoring:
- parameter names, constraints and defaults: `{id:int}`, `{id?}` and `{bookId}` match `{id}`;
- leading prefix segments the label left out: `/books` matches `/api/books`;
- letter case and a trailing `/`.

Only a unique match is applied. The entry point becomes the endpoint's exact name, and the model's label is kept as
`domainMeta.entryPointLabel`. An entry point that is a file path (as the domain-coverage request writes them)
isn't a route, and is left alone.

The domain graph may also hold endpoint nodes of its own, under the same labels. The graph gate reads both graphs,
so each was an entry point owned by no slice (run 51485219274). One that names a knowledge-graph endpoint is merged
into it: its edges point at the knowledge graph's node, and the duplicate goes.
"""
import json
import pathlib
import re
import sys

ROUTE = re.compile(r"^(?:(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+)?(/\S*)$", re.I)
PARAM = re.compile(r"\{([^{}:?=*]+)[^{}]*\}")


def parse(label):
    m = ROUTE.match(str(label or "").strip())
    if not m:
        return None
    verb = (m.group(1) or "").upper()
    path = PARAM.sub("{}", m.group(2)).rstrip("/").lower() or "/"     # a parameter is its position, not its name
    return verb, path


def matches(flow, endpoint):
    fverb, fpath = flow
    everb, epath = endpoint
    if fverb and everb and fverb != everb:
        return False
    if fpath == epath:
        return True
    return epath.endswith(fpath) and epath[: len(epath) - len(fpath)].startswith("/") and fpath.startswith("/")


def align(knowledge, domain):
    """Rewrite matching flow entry points in `domain` (a dict) in place; return how many changed."""
    endpoints = [(n["name"], parse(n["name"])) for n in knowledge.get("nodes") or []
                 if n.get("type") == "endpoint" and parse(n.get("name"))]
    changed = 0
    for node in domain.get("nodes") or []:
        meta = node.get("domainMeta")
        if node.get("type") != "flow" or not isinstance(meta, dict):
            continue
        label = meta.get("entryPoint")
        flow = parse(label)
        if flow is None:
            continue
        hits = [name for name, ep in endpoints if matches(flow, ep)]
        if len(hits) > 1 and flow[0]:
            hits = [h for h in hits if parse(h)[0] == flow[0]] or hits
        if len(hits) == 1 and hits[0] != label:
            meta.setdefault("entryPointLabel", label)
            meta["entryPoint"] = hits[0]
            changed += 1
    return changed


def merge_endpoints(knowledge, domain):
    """A domain-graph endpoint (or command) that names a knowledge-graph endpoint is that endpoint: the domain
    graph's edges are pointed at the knowledge graph's node and the duplicate is dropped. The graph gate reads both
    graphs, so a duplicate was an entry point owned by no slice and reaching no data (M7: run 51485219274 failed on
    `GET /books` and `GET /books/{id}`, the LLM's labels for `/api/books…`). One that matches nothing stays, for the
    gate to judge. Returns how many were merged."""
    endpoints = [(n["id"], n["name"], parse(n["name"])) for n in knowledge.get("nodes") or []
                 if n.get("type") in ("endpoint", "command") and parse(n.get("name"))]
    redirect = {}
    for node in domain.get("nodes") or []:
        if node.get("type") not in ("endpoint", "command"):
            continue
        mine = parse(node.get("name"))
        if mine is None:
            continue
        hits = [(i, name) for i, name, ep in endpoints if matches(mine, ep)]
        if len(hits) > 1 and mine[0]:
            hits = [h for h in hits if parse(h[1])[0] == mine[0]] or hits
        if len(hits) == 1 and hits[0][0] != node["id"]:
            redirect[node["id"]] = hits[0][0]
    if not redirect:
        return 0
    domain["nodes"] = [n for n in domain["nodes"] if n.get("id") not in redirect]
    seen, edges = set(), []
    for e in domain.get("edges") or []:
        e = dict(e, source=redirect.get(e.get("source"), e.get("source")),
                 target=redirect.get(e.get("target"), e.get("target")))
        key = (e["source"], e["target"], e.get("type"))
        if e["source"] != e["target"] and key not in seen:
            seen.add(key)
            edges.append(e)
    domain["edges"] = edges
    return len(redirect)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    kg_path, dg_path = map(pathlib.Path, argv)
    if not dg_path.is_file():
        print(f"align-domain: no {dg_path}; nothing to align")
        return 0
    try:
        knowledge = json.loads(kg_path.read_text(encoding="utf-8"))
        domain = json.loads(dg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:      # the routes come from the knowledge graph: without it, nothing aligns
        print(f"align-domain: can't read the graphs: {e}", file=sys.stderr)
        return 2
    merged = merge_endpoints(knowledge, domain)
    changed = align(knowledge, domain)
    if changed or merged:
        dg_path.write_text(json.dumps(domain, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"AFS-RESULT tool=align-domain changed={changed} merged_endpoints={merged}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import afs_trace
    afs_trace.run(main)
