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


def blob_at(rev, path, root=None):
    r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{rev}:{path}"], capture_output=True, text=True,
                       cwd=root)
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


SOURCE_EXT = (".cs", ".vb", ".fs", ".java", ".kt", ".py", ".ts", ".js", ".rb", ".go", ".php")


def _git(root, *args):
    r = subprocess.run(["git", *args], capture_output=True, text=True, cwd=root)
    return r.stdout if r.returncode == 0 else ""


def schema_files(root, rev, tables):
    """Files at `rev` that define each table: the file declaring the entity type (`class|record|struct <T>`) and,
    for EF, the context exposing it (`DbSet<T>`). Inventoried as data files, so the baseline names its schema
    even when the app has no migrations or SQL (M7, WSL on adopt#25: `data.files` was empty; the schema was a
    DbContext and an entity class, created at runtime)."""
    out = {}
    for t in tables:
        found = set()
        for pattern in (rf"\b(class|record|struct)\s+{re.escape(t)}\b", rf"DbSet<\s*{re.escape(t)}\s*>"):
            for line in _git(root, "grep", "-l", "-E", pattern, rev, "--").splitlines():
                path = line.split(":", 1)[1] if ":" in line else line
                if path.endswith(SOURCE_EXT) and not path.startswith(NOT_TARGET) and not TEST.search(path):
                    found.add(path)
        out[t] = sorted(found)
    return out


def cs_parser_available():
    try:
        import tree_sitter  # noqa: F401
        import tree_sitter_c_sharp  # noqa: F401
        return True
    except ImportError:
        return False


def columns(text, entity):
    """The entity's properties in C#: name, type and attributes (tree-sitter), or None for another language."""
    if not cs_parser_available():
        return None
    import tree_sitter
    import tree_sitter_c_sharp
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_c_sharp.language()))
    src = text.encode("utf-8")
    tree = parser.parse(src)
    cols = []

    def walk(node):
        if node.type in ("class_declaration", "record_declaration", "struct_declaration"):
            name = node.child_by_field_name("name")
            if name is not None and src[name.start_byte:name.end_byte].decode() == entity:
                body = node.child_by_field_name("body")
                for m in (body.named_children if body is not None else []):
                    if m.type != "property_declaration":
                        continue
                    typ, nm = m.child_by_field_name("type"), m.child_by_field_name("name")
                    attrs = [" ".join(src[a.start_byte:a.end_byte].decode().split())
                             for a in m.named_children if a.type == "attribute_list"]
                    cols.append({"name": src[nm.start_byte:nm.end_byte].decode(),
                                 "type": src[typ.start_byte:typ.end_byte].decode(), "attributes": attrs})
                return
        for c in node.named_children:
            walk(c)
    walk(tree.root_node)
    return cols


def schema(root=".", rev=None, doc=None):
    """The schema as the code at `rev` (default: the adoption commit) defines it, for each inventoried table:
    its defining files with their blobs, and the entity's columns where the language is parsed (C#). What a fluent
    configuration (`OnModelCreating`) sets shows only as the context file's blob."""
    doc = doc or load(pathlib.Path(root) / ADOPTION) or {}
    rev = rev or doc.get("adopted_at")
    tables = (doc.get("data") or {}).get("tables") or []
    out = []
    for t, files in schema_files(root, rev, tables).items():
        cols, cols_from = None, None
        entries = []
        for f in files:
            entries.append({"path": f, "blob": blob_at(rev, f, root)})
            if f.endswith(".cs") and cols is None:
                found = columns(_git(root, "show", f"{rev}:{f}"), t)
                if found:
                    cols, cols_from = found, f
        out.append({"table": t, "files": entries, "columns": cols, "columns_from": cols_from})
    return {"rev": rev, "tables": out}


def schema_changes(before, after):
    """Column differences between two `schema()` results: added, removed and changed (type or attributes)."""
    changes = []
    old = {t["table"]: t for t in before["tables"]}
    for t in after["tables"]:
        o = old.get(t["table"]) or {"columns": [], "files": []}
        oc = {c["name"]: c for c in o.get("columns") or []}
        nc = {c["name"]: c for c in t.get("columns") or []}
        for n in sorted(set(oc) - set(nc)):
            changes.append(f"{t['table']}.{n}: removed")
        for n in sorted(set(nc) - set(oc)):
            changes.append(f"{t['table']}.{n}: added ({nc[n]['type']})")
        for n in sorted(set(oc) & set(nc)):
            if (oc[n]["type"], oc[n]["attributes"]) != (nc[n]["type"], nc[n]["attributes"]):
                changes.append(f"{t['table']}.{n}: {oc[n]['type']} {oc[n]['attributes']} -> "
                               f"{nc[n]['type']} {nc[n]['attributes']}")
        ob = {f["path"]: f["blob"] for f in o.get("files") or []}
        for f in t.get("files") or []:
            if f["path"] in ob and ob[f["path"]] != f["blob"] and f["path"] != t.get("columns_from"):
                changes.append(f"{f['path']}: changed (fluent configuration is not parsed; read the diff)")
    return changes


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
        "data": {"files": sorted({p for p, _ in files if DATA.search(p)}
                                 | {f for fs in schema_files(root, commit, sorted(t for t in tables if t)).values()
                                    for f in fs}),
                 "tables": sorted(t for t in tables if t)},
        "tests": [p for p, _ in files if TEST.search(p)],
    }
