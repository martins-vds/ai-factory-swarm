"""The adoption baseline (ADR-0112): a migration the harness did not start, recorded once at setup.

`.migration/adoption.yaml` is written by `afs-adopt inventory` in the setup PR and never changed after (bootstrap lists
it in installed.json, so check_installed refuses an edit). It records, at `adopted_at`:

  entry_points   the endpoints the target's graph rule packs read from the code ({verb, route, file}); never a
                 model's, which vary from build to build of the same tree
  files          tracked target files and their blob hashes (not .migration/, .github/ or the legacy source)
  data           schema files (EF Core migrations and model snapshots, SQL scripts) and the tables the rule packs found
  tests          test files

What is still unverified is derived, never written back (`afs-adopt status`):
  - an inventoried entry point that no slice owns is "adopted, unverified" (graph_gate: a warning, not unowned);
  - an inventoried file unchanged since adoption (same blob) and in no plan ticket's `files` is left out of full
    mutation (afs-mutation --all: "adopted, not measured"). Any change to it, or a ticket that claims it (a file, a
    folder or a glob in `files`), brings it in.
Adoption is done when no inventoried entry point is unowned, no capability is `adopted`, and every unmeasured file is
claimed or ruled out by the operator in `.migration/adoption-rulings.yaml` (`files: [{path, ruling, reason}]`). An
entry point an adoption slice removed on purpose is ruled out the same way (`entry_points: [{verb, route, file,
ruling, reason}]`).
"""
import pathlib
import re
import subprocess

ADOPTION = pathlib.Path(".migration/adoption.yaml")
NOT_TARGET = (".migration/", ".github/", ".source/", ".afs-local/")
DATA = re.compile(r"(^|/)(Migrations?/|migrations/)|\.sql$|ModelSnapshot\.cs$", re.I)
TEST = re.compile(r"(^|/)tests?/|\.Tests?/|(^|/)test_[^/]*\.py$|_test\.py$|Tests?\.cs$")
RULINGS = pathlib.Path(".migration/adoption-rulings.yaml")


def load(path=ADOPTION):
    """The committed baseline, or None for a migration the harness started."""
    import yaml
    p = pathlib.Path(path)
    if not p.is_file():
        return None
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or None
    except (OSError, yaml.YAMLError):
        return None


def route_key(name, file):
    """(VERB or "", /path, file) of an endpoint name: `GET /api/books`, `GET books`, `/api/x`."""
    m = re.fullmatch(r"([A-Z]+)\s+(\S+)", str(name or "").strip())
    verb, path = (m[1], m[2]) if m else ("", str(name or "").strip())
    return verb, path if path.startswith("/") else "/" + path, file


def entry_keys(doc):
    return {(e.get("verb") or "", e.get("route"), e.get("file")) for e in (doc or {}).get("entry_points") or []}


def is_adopted_entry(node, doc):
    """Whether a graph endpoint node is one the baseline inventoried (matched on verb, route and file)."""
    if not doc or node.get("type") != "endpoint":
        return False
    return route_key(node.get("name"), node.get("filePath")) in entry_keys(doc)


def is_claimed(path, claimed):
    """Whether a ticket's `files` entry covers `path`: the file itself, a folder (`src/App/`, or `src/App` naming a
    folder), or a glob (`src/**/*.cs`). The stand-in's tickets name folders (WSL review of #421)."""
    import fnmatch
    for entry in claimed:
        e = str(entry).strip()
        if not e:
            continue
        if path == e or path.startswith(e.rstrip("/") + "/"):
            return True
        if any(ch in e for ch in "*?[") and fnmatch.fnmatch(path, e):
            return True
    return False


def _rulings(path=RULINGS):
    import yaml
    p = pathlib.Path(path)
    if not p.is_file():
        return {}
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _valid_ruling(r):
    return (isinstance(r, dict) and re.fullmatch(r"[\w.-]+/[\w.-]+#\d+", str(r.get("ruling") or ""))
            and str(r.get("reason") or "").strip())


def ruled_files(path=RULINGS):
    """Files the operator ruled out of measurement (generated code, startup glue): {path: ruling}. Each entry needs
    `ruling:` (owner/repo#N) and `reason:`; adoption is done only when every unmeasured file is claimed or ruled."""
    return {str(r["path"]): r for r in _rulings(path).get("files") or [] if _valid_ruling(r) and r.get("path")}


def ruled_entry_points(path=RULINGS):
    """Inventoried entry points the operator ruled out ({(verb, route, file): ruling}): one an adoption slice removed on
    purpose (the legacy app never had it), so no slice will ever own it. Same `ruling:` and `reason:` as `files`."""
    return {((r.get("verb") or ""), str(r["route"]), str(r["file"])): r
            for r in _rulings(path).get("entry_points") or [] if _valid_ruling(r) and r.get("route") and r.get("file")}


def claimed_files(plan_dir=".migration/plan"):
    """`files` entries of every plan ticket (files, folders or globs): a slice has taken them on (is_claimed)."""
    import yaml
    out = set()
    for f in sorted(pathlib.Path(plan_dir).glob("*.tickets.yaml")):
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        for t in doc.get("tickets") or []:
            out.update(str(x) for x in (t.get("files") or []) if isinstance(t, dict))
    return out


def blob_at(rev, path):
    r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{rev}:{path}"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def mutation_exempt(doc, rev="HEAD", claimed=None):
    """Inventoried files still exactly as adopted and claimed by no ticket: left out of full mutation."""
    if not doc:
        return set()
    claimed = claimed_files() if claimed is None else claimed
    out = set()
    for f in doc.get("files") or []:
        path = f.get("path")
        if path and not is_claimed(path, claimed) and blob_at(rev, path) == f.get("blob"):
            out.add(path)
    return out


def _tracked(rev, root="."):
    r = subprocess.run(["git", "ls-tree", "-r", "--full-tree", rev], capture_output=True, text=True, check=True,
                       cwd=root)
    out = []
    for line in r.stdout.splitlines():
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob" and not path.startswith(NOT_TARGET):
            out.append((path, parts[2]))
    return out


def inventory(root=".", rev="HEAD", packs=(), harness_commit=None, rules_dir=None, today=None):
    """The baseline document for the checked-out commit: each graph rule pack runs over the working tree, so the
    commit must be HEAD (and the tree clean, which the callers check), or entry points and files would describe
    different trees (WSL review of #421)."""
    if rev != "HEAD":
        raise ValueError("adoption inventories the checked-out HEAD; check out the commit to adopt first")
    import datetime
    root = pathlib.Path(root)
    commit = subprocess.run(["git", "rev-parse", rev], capture_output=True, text=True, check=True,
                            cwd=root).stdout.strip()
    files = _tracked(commit, root)
    entries, tables = set(), set()
    if packs:
        import enrich_graph
        import graph_rules
        g = enrich_graph.Graph({"nodes": [], "edges": []})
        for pack in packs:
            graph_rules.enrich(g, root, pack, None)
        for n in g.doc["nodes"]:
            if n.get("type") == "endpoint" and enrich_graph.TAG in (n.get("tags") or []):
                entries.add(route_key(n.get("name"), n.get("filePath")))
            elif n.get("type") == "table":
                tables.add(n.get("name"))
    return {
        "adr": "ADR-0112",
        "adopted_at": commit,
        "harness_commit": harness_commit,
        "date": (today or datetime.date.today()).isoformat(),
        "entry_points": [{"verb": v or None, "route": r, "file": f} for v, r, f in sorted(entries)],
        "files": [{"path": p, "blob": b} for p, b in files],
        "data": {"files": [p for p, _ in files if DATA.search(p)], "tables": sorted(t for t in tables if t)},
        "tests": [p for p, _ in files if TEST.search(p)],
    }
