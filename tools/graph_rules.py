#!/usr/bin/env python3
"""Graph rule packs: framework links as data, matched with tree-sitter (ADR-0101).

A hand-written enricher (enrich_graph.py's `java-ee`, `django`) is Python code. A rule pack is a YAML file
that says the same things as tree-sitter queries plus what each match adds to the graph, so most of a new
stack's graph support is data an onboarding agent can draft and a person can review.

    enricher: aspnet-mvc5            # the name profile graph.enrich uses
    language: c_sharp                # a tree-sitter grammar: tree_sitter_<language> must be importable
    files: ["**/*.cs"]               # globs under the analysed folder (bin/, obj/, .git skipped)
    rules:                           # run in order, each over every file, so a rule can use what earlier ones defined
      - id: ef-dbset-table
        query: |                     # a tree-sitter query; @names capture text
          (property_declaration
            type: (generic_name (identifier) @g (#eq? @g "DbSet") (type_argument_list (identifier) @entity))
            name: (identifier) @prop)
        emit:                        # in order; each step may refer to the steps before it
          - node: {type: table, name: "{entity}"}            # id type:<file>:<name>; `path:` names another file
          - define: {key: "dbset:{prop}", value: "{node}"}   # a name later rules can look up
      - id: ef-read
        query: |
          (invocation_expression function: (member_access_expression
            expression: (member_access_expression name: (identifier) @set)
            name: (identifier) @op (#match? @op "^(Where|Find|First|FirstOrDefault|Single|ToList|Any|Count)$")))
        emit:
          - edge: {type: reads_from, from: "{method}", to: "{@dbset:{set}}"}

Templates: `{capture}` is the captured text (the first capture of that name), `{@key}` looks up a defined name
(itself a template), and filters follow a bar: `{controller|strip_suffix:Controller}`, `|lower`, `|upper`,
`|unquote`, `|default:GET`. Built in: `{file}` (the file, relative to the analysed folder), `{line}`, `{node}`
(the last node this match added), `{class}` / `{class_name}` and `{method}` / `{method_name}` (the enclosing
type and method: the graph's own node when Graphify made one, else a new one), `{project_dir}` (the nearest
folder at or above the file with a *.csproj, *.fsproj, *.vbproj, pyproject.toml, package.json or pom.xml).

A step whose template can't be filled (a missing capture, an undefined name) is skipped, and counted as
unresolved, never guessed. `node` with `require_file: true` is added only when its `path` exists.
Every added node and edge carries `afs-enriched:<pack>/<rule>` (enrich_graph.Graph).
"""
import fnmatch
import importlib
import pathlib
import re

import yaml

SKIP_DIRS = {".git", "bin", "obj", "node_modules", ".venv", "venv", "__pycache__", ".migration"}
PROJECT_MARKERS = ("*.csproj", "*.fsproj", "*.vbproj", "pyproject.toml", "package.json", "pom.xml")
METHOD_TYPES = {"method_declaration", "constructor_declaration", "local_function_statement", "function_definition",
                "method_definition", "function_declaration", "accessor_declaration", "operator_declaration"}
CLASS_TYPES = {"class_declaration", "record_declaration", "struct_declaration", "interface_declaration",
               "class_definition", "class"}
TEMPLATE = re.compile(r"\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}")


class RulePackError(Exception):
    pass


class Unresolved(Exception):
    pass


def load(path):
    doc = yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8")) or {}
    for key in ("enricher", "language", "rules"):
        if not doc.get(key):
            raise RulePackError(f"{path}: a rule pack needs `{key}`")
    for i, r in enumerate(doc["rules"]):
        if not isinstance(r, dict) or not r.get("id") or not r.get("query") or not r.get("emit"):
            raise RulePackError(f"{path}: rules[{i}] needs `id`, `query` and `emit`")
        for step in r["emit"]:
            if not isinstance(step, dict) or len(step) != 1 or next(iter(step)) not in ("node", "edge", "define"):
                raise RulePackError(f"{path}: rule {r['id']}: each emit step is one of node, edge, define")
    return doc


def language(name):
    try:
        import tree_sitter
        grammar = importlib.import_module(f"tree_sitter_{name}")
    except ImportError as exc:
        raise RulePackError(f"rule packs for {name} need the tree-sitter and tree_sitter_{name} packages") from exc
    return tree_sitter, tree_sitter.Language(grammar.language())


def source_files(root, globs):
    root = pathlib.Path(root)
    for p in sorted(root.rglob("*")):
        if not p.is_file() or SKIP_DIRS & set(p.relative_to(root).parts):
            continue
        rel = p.relative_to(root).as_posix()
        if any(fnmatch.fnmatchcase(rel, g) or fnmatch.fnmatchcase(rel, g.removeprefix("**/")) for g in globs):
            yield p, rel


def ancestor(node, types):
    n = node.parent
    while n is not None and n.type not in types:
        n = n.parent
    return n


def name_of(node):
    child = node.child_by_field_name("name") if node is not None else None
    return child.text.decode() if child is not None else None


def project_dir(path, root):
    d = path.parent
    root = pathlib.Path(root)
    while True:
        if any(next(d.glob(m), None) for m in PROJECT_MARKERS):
            return d.relative_to(root).as_posix() if d != root else "."
        if d == root or root not in d.parents:
            return "."
        d = d.parent


class Match:
    """One query match in one file: its captures and the context templates may use."""

    def __init__(self, engine, rule, rel, path, captures):
        self.engine, self.rule, self.rel, self.path, self.captures = engine, rule, rel, path, captures
        first = min((n for ns in captures.values() for n in ns), key=lambda n: n.start_byte, default=None)
        self.anchor = first
        self.node_id = None

    def value(self, name):
        g, engine = self.engine.g, self.engine
        if name in self.captures:
            return self.captures[name][0].text.decode()
        if name == "file":
            return self.rel
        if name == "line":
            return str(self.anchor.start_point[0] + 1) if self.anchor else "1"
        if name == "node":
            if not self.node_id:
                raise Unresolved(name)
            return self.node_id
        if name == "project_dir":
            return project_dir(self.path, engine.root)
        cls = ancestor(self.anchor, CLASS_TYPES) if self.anchor else None
        if name == "class_name":
            return name_of(cls) or _missing(name)
        if name == "class":
            return engine.code_node("class", self.rel, name_of(cls) or _missing(name), cls, self.rule)
        meth = ancestor(self.anchor, METHOD_TYPES) if self.anchor else None
        if name == "method_name":
            return name_of(meth) or _missing(name)
        if name == "method":
            if meth is None or not name_of(meth):
                return self.value("class")
            qual = f"{name_of(cls)}.{name_of(meth)}" if cls is not None and name_of(cls) else name_of(meth)
            return engine.code_node("method", self.rel, qual, meth, self.rule)
        raise Unresolved(name)

    def fill(self, template):
        def one(m):
            expr = m.group(1)
            parts = expr.split("|")
            head, filters = parts[0], parts[1:]
            if head.startswith("@"):
                key = self.fill(head[1:])
                if key not in self.engine.defined:
                    if not any(f.startswith("default:") for f in filters):
                        raise Unresolved(head)
                    text = None
                else:
                    text = self.engine.defined[key]
            else:
                try:
                    text = self.value(head)
                except Unresolved:
                    if not any(f.startswith("default:") for f in filters):
                        raise
                    text = None
            has_default = any(f.startswith("default:") for f in filters)
            for f in filters:
                op, _, arg = f.partition(":")
                if op == "default":
                    text = arg if not text else text
                elif text is None:
                    if has_default:
                        continue                  # nothing to filter yet: the default comes later
                    raise Unresolved(head)
                elif op == "strip_suffix":
                    text = text[:-len(arg)] if arg and text.endswith(arg) and text != arg else text
                elif op == "strip_prefix":
                    text = text[len(arg):] if arg and text.startswith(arg) and text != arg else text
                elif op == "lower":
                    text = text.lower()
                elif op == "upper":
                    text = text.upper()
                elif op == "unquote":
                    text = text[1:-1] if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'" else text
                else:
                    raise RulePackError(f"rule {self.rule}: unknown filter {op}")
            if text is None:
                raise Unresolved(head)
            return text
        return TEMPLATE.sub(one, template)


def _missing(name):
    raise Unresolved(name)


class Engine:
    def __init__(self, g, root, pack):
        self.g, self.root, self.pack = g, pathlib.Path(root), pack
        self.defined = {}
        self.unresolved = 0

    def code_node(self, ntype, rel, name, ts_node, rule):
        """The graph's own node for this type or method (Graphify's, by file and name), else a new one."""
        for n in self.g.nodes.values():
            if n.get("filePath") == rel and n.get("name") == name and n.get("type") in (ntype, "function"):
                return n["id"]
        line = ts_node.start_point[0] + 1 if ts_node is not None else None
        return self.g.node(ntype, rel, name, rule, line=line)

    def run(self):
        ts, lang = language(self.pack["language"])
        parser = ts.Parser(lang)
        files = [(p, rel, parser.parse(p.read_bytes()).root_node)
                 for p, rel in source_files(self.root, self.pack.get("files") or ["**/*"])]
        for rule in self.pack["rules"]:
            tag = f"{self.pack['enricher']}/{rule['id']}"
            try:
                query = ts.Query(lang, rule["query"])
            except Exception as exc:               # tree_sitter.QueryError, with the position
                raise RulePackError(f"rule {tag}: bad query: {exc}") from exc
            for path, rel, tree in files:
                for _, captures in ts.QueryCursor(query).matches(tree):
                    self.apply(Match(self, tag, rel, path, captures), rule["emit"])
        return self

    def apply(self, m, steps):
        for step in steps:
            kind, spec = next(iter(step.items()))
            try:
                if kind == "define":
                    self.defined[m.fill(spec["key"])] = m.fill(spec["value"])
                elif kind == "node":
                    path = m.fill(spec["path"]) if spec.get("path") else m.rel
                    path = str(pathlib.PurePosixPath(path))
                    if spec.get("require_file") and not (self.root / path).is_file():
                        raise Unresolved(path)
                    m.node_id = self.g.node(spec["type"], path, m.fill(spec.get("name", "")), m.rule,
                                            summary=m.fill(spec["summary"]) if spec.get("summary") else "",
                                            line=int(m.value("line")) if not spec.get("path") else None)
                else:
                    self.g.edge(m.fill(spec["from"]), m.fill(spec["to"]), spec["type"], m.rule,
                                weight=spec.get("weight", 0.8))
            except Unresolved:
                self.unresolved += 1


def enrich(g, root, pack_path):
    """Run a rule pack over the analysed folder; returns the number of steps left unresolved."""
    return Engine(g, root, load(pack_path)).run().unresolved


def main(argv=None):
    """Try a rule pack on a folder without changing any graph: what it adds, and what it leaves unresolved.
    The onboarding flow (ADR-0101) runs this on a draft pack; enrich_graph.py --rules applies it."""
    import argparse
    import collections
    import json
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import enrich_graph
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("pack")
    ap.add_argument("--root", required=True, help="the folder to match against")
    ap.add_argument("--graph", help="a knowledge graph whose method and class nodes the links should reuse")
    a = ap.parse_args(argv)
    doc = json.loads(pathlib.Path(a.graph).read_text(encoding="utf-8")) if a.graph else {"nodes": [], "edges": []}
    g = enrich_graph.Graph(doc)
    try:
        unresolved = enrich(g, a.root, a.pack)
    except RulePackError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    by_rule = collections.Counter(t for n in doc["nodes"] for t in n.get("tags", [])[1:])
    by_rule.update(e["description"].split(" ")[0].split(":", 1)[1] for e in doc["edges"]
                   if e.get("description", "").startswith("afs-enriched:"))
    for rule, count in sorted(by_rule.items()):
        print(f"  {rule}: {count}")
    summary = " ".join(f"{k.replace(':', '_')}={v}" for k, v in sorted(g.added.items()))
    print(f"AFS-RESULT gate=graph-rules pack={pathlib.Path(a.pack).stem} unresolved={unresolved} {summary}".rstrip())
    return 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
