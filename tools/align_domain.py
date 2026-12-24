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


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    kg_path, dg_path = map(pathlib.Path, argv)
    if not dg_path.is_file():
        print(f"align-domain: no {dg_path}; nothing to align")
        return 0
    knowledge = json.loads(kg_path.read_text(encoding="utf-8"))
    domain = json.loads(dg_path.read_text(encoding="utf-8"))
    changed = align(knowledge, domain)
    if changed:
        dg_path.write_text(json.dumps(domain, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"AFS-RESULT tool=align-domain changed={changed}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import afs_trace
    afs_trace.run(main)
