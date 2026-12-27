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

A rule may narrow its matches with `where:` regexes: `construct` / `not_construct` on the matched text (the
`@construct` capture, else the whole match), and `method` / `not_method` on the enclosing method's text. They say
what a query can't: "a method without an [ActionName] attribute", "a read in a method that calls SaveChanges".

`extract:` regexes (`construct` or `method`) with named groups add template values the query can't capture, such
as the verb of `[HttpPost, ActionName("Delete")]`, which shares one attribute list with the name.

Templates: `{capture}` is the captured text (the first capture of that name), `{@key}` looks up a defined name
(itself a template), and filters follow a bar: `{controller|strip_suffix:Controller}`, `|lower`, `|upper`,
`|unquote`, `|route_params` (route constraints dropped: `{id:int}` -> `{id}`), `|default:GET`, and `|absent` (fills with nothing when the capture is missing, and fails when it
is there: for an `if:` that says "no [HttpPost]"). `{=id}` is a literal `{id}` (a route parameter). Built in: `{file}` (the file, relative to the analysed folder), `{line}`, `{node}`
(the last node this match added), `{class}` / `{class_name}` and `{method}` / `{method_name}` (the enclosing
type and method: the graph's own node when Graphify made one, else a new one), `{project_dir}` (the nearest
folder at or above the file with a *.csproj, *.fsproj, *.vbproj, pyproject.toml, package.json or pom.xml), and
`{functions_route_prefix}` (`/api/`, or the nearest host.json's `extensions.http.routePrefix` as `/<prefix>/`, `/`
when empty).

A step whose template can't be filled (a missing capture, an undefined name) is skipped, and counted as
unresolved, never guessed. A step's `if:` template is a condition: when it can't be filled the step is skipped
without counting ("only for the route's default action"). `node` with `require_file: true` is added only when its `path` exists.
Every added node and edge carries `afs-enriched:<pack>/<rule>` (enrich_graph.Graph).

**Ask rules (ADR-0102).** A rule with `ask:` instead of `emit:` matches what the other rules can't classify (a
custom route attribute, routes registered in code). Its question is answered once by a model, in a fixed schema,
and recorded; graph builds replay the record and never call a model:

      - id: custom-route
        query: (method_declaration (attribute_list (attribute name: (identifier) @a (#match? @a "Route$"))) @construct
        ask: {question: "Which HTTP endpoint does this method serve, and which tables does it read or write?"}

- A construct (the `@construct` capture, else the whole match) is keyed by pack, rule, file and its text's
  SHA-256. Its recorded **resolution** (`.migration/graphs/<side>/resolutions.yaml`) is applied while the hash
  matches: `kind: endpoint` adds the endpoint `"<http_method> <route>"` routing to the enclosing method (or to the
  `handler` the answer names, `Class.Method`, for a construct that only registers it), and
  `reads` / `writes` name tables (existing table nodes, by name) it reads from and writes to.
- Those links are **provisional** (`provisional: true`): planning uses them, and graph_gate.py leaves them out
  until the resolution records `confirmed_by` (a recording, a characterization test, or the operator).
- A construct with no resolution, or whose code changed, is **pending**: `graph_rules.py --ask` asks the model
  through the Copilot SDK (web search allowed), validates the answer against RESOLUTION_SCHEMA and records it
  with the model, the date and the cited sources. Nothing else ever calls a model.
"""
import datetime
import fnmatch
import hashlib
import importlib
import json
import pathlib
import re

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml", "jsonschema")
except ImportError:
    pass
import yaml

SKIP_DIRS = {".git", "bin", "obj", "node_modules", ".venv", "venv", "__pycache__", ".migration", ".source", ".afs-local"}
PROJECT_MARKERS = ("*.csproj", "*.fsproj", "*.vbproj", "pyproject.toml", "package.json", "pom.xml")
METHOD_TYPES = {"method_declaration", "constructor_declaration", "local_function_statement", "function_definition",
                "method_definition", "function_declaration", "accessor_declaration", "operator_declaration"}
CLASS_TYPES = {"class_declaration", "record_declaration", "struct_declaration", "interface_declaration",
               "class_definition", "class"}
TEMPLATE = re.compile(r"\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}")


RESOLUTION_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["kind", "sources", "confidence"],
    "properties": {
        "kind": {"enum": ["endpoint", "page", "table", "none"]},
        "route": {"type": "string"}, "http_method": {"type": "string"},
        "handler": {"type": "string", "description": "Class.Method that handles it, when the construct only registers it"},
        "reads": {"type": "array", "items": {"type": "string"}},
        "writes": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
}


BUILT_INS = {"file", "line", "node", "class", "class_name", "method", "method_name", "project_dir",
             "functions_route_prefix"}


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
        if isinstance(r, dict) and isinstance(r.get("query"), str):
            shadow = sorted(set(re.findall(r"@(\w+)", r["query"])) & BUILT_INS)
            if shadow:      # azure-functions draft: a capture named @method hid {method}, linking a bare name
                raise RulePackError(f"{path}: rule {r.get('id')}: capture(s) {shadow} shadow built-in template values; "
                                    "rename them")
        if not isinstance(r, dict) or not r.get("id") or not r.get("query") or bool(r.get("emit")) == bool(r.get("ask")):
            raise RulePackError(f"{path}: rules[{i}] needs `id`, `query` and either `emit` or `ask`")
        bad = (set(r.get("where") or {}) - {"construct", "not_construct", "method", "not_method"}) | \
              (set(r.get("extract") or {}) - {"construct", "method"})
        if bad:
            raise RulePackError(f"{path}: rule {r['id']}: unknown `where` key(s) {sorted(bad)}")
        if r.get("ask") and not (r["ask"] or {}).get("question"):
            raise RulePackError(f"{path}: rule {r['id']}: `ask` needs a `question`")
        for step in r.get("emit") or []:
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
    """The nearest node of these types at or above `node`."""
    n = node
    while n is not None and n.type not in types:
        n = n.parent
    return n


def name_of(node):
    child = node.child_by_field_name("name") if node is not None else None
    return child.text.decode() if child is not None else None


def host_route_prefix(host_json):
    """An Azure Functions host.json's HTTP route prefix: `extensions.http.routePrefix`, default `api`."""
    try:
        doc = json.loads(pathlib.Path(host_json).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return "api"
    value = ((doc.get("extensions") or {}).get("http") or {}).get("routePrefix") if isinstance(doc, dict) else None
    return "api" if value is None else str(value).strip("/")


def functions_route_prefix(path, root):
    """`/api/`, or `/<routePrefix>/`, or `/` for an empty prefix: from the host.json nearest above the file (a
    Functions project keeps one beside its .csproj), `api` when there is none."""
    d, root = pathlib.Path(path).parent, pathlib.Path(root)
    while True:
        if (d / "host.json").is_file():
            prefix = host_route_prefix(d / "host.json")
            return f"/{prefix}/" if prefix else "/"
        if d == root or root not in d.parents:
            return "/api/"
        d = d.parent


def functions_route_prefixes(root, skip=(".source", ".git", "node_modules", "bin", "obj", ".afs-local", "runs")):
    """Every route prefix the target's Functions hosts declare (graph_gate: an endpoint restated without one). The
    tracked host.json files when the target is a git checkout (WSL review of #418), else a walk that skips the
    legacy source, build output and session folders."""
    root = pathlib.Path(root)
    import subprocess
    r = subprocess.run(["git", "-C", str(root), "ls-files", "--", "host.json", "**/host.json"],
                       capture_output=True, text=True)
    found = [root / f for f in r.stdout.split()] if r.returncode == 0 else \
        [h for h in root.rglob("host.json") if not any(part in skip for part in h.relative_to(root).parts)]
    return {host_route_prefix(h) for h in found if h.is_file()}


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
        # the innermost capture: `{method}` of a query that starts at the class is the method the match ends in
        self.anchor = max((n for ns in captures.values() for n in ns), key=lambda n: n.start_byte, default=None)
        self.node_id = None

    def construct_text(self):
        nodes = self.captures.get("construct") or [n for ns in self.captures.values() for n in ns]
        if not nodes:
            return ""
        start = min(n.start_byte for n in nodes)
        end = max(n.end_byte for n in nodes)
        return self.path.read_bytes()[start:end].decode("utf-8", "replace")

    def method_text(self):
        meth = ancestor(self.anchor, METHOD_TYPES) if self.anchor else None
        return meth.text.decode("utf-8", "replace") if meth is not None else ""

    def passes(self, where):
        """The rule's `where:` regexes (re.S), all of which must hold."""
        for key, text in (("construct", self.construct_text), ("method", self.method_text)):
            if where.get(key) and not re.search(where[key], text(), re.S):
                return False
            if where.get(f"not_{key}") and re.search(where[f"not_{key}"], text(), re.S):
                return False
        return True

    def extract(self, spec):
        """`extract:` regexes with named groups, on the construct's or the enclosing method's text: each group that
        matched becomes a template value, as a capture would."""
        self.extracted = {}
        for key, text in (("construct", self.construct_text), ("method", self.method_text)):
            if spec.get(key):
                found = re.search(spec[key], text(), re.S)
                if found:
                    self.extracted.update({k: v for k, v in found.groupdict().items() if v is not None})

    def value(self, name):
        g, engine = self.engine.g, self.engine
        if name in getattr(self, "extracted", {}):
            return self.extracted[name]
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
        if name == "functions_route_prefix":
            return functions_route_prefix(self.path, engine.root)
        meth_or_anchor = ancestor(self.anchor, METHOD_TYPES) if self.anchor else None
        cls = ancestor(meth_or_anchor or self.anchor, CLASS_TYPES) if self.anchor else None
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
            if expr.startswith("="):            # `{=id}` is the literal `{id}`: a route parameter
                return "{" + expr[1:] + "}"
            parts = expr.split("|")
            head, filters = parts[0], parts[1:]
            if head.startswith("@"):
                key = self.fill(head[1:])
                if key not in self.engine.defined:
                    if not any(f.startswith("default:") or f == "absent" for f in filters):
                        raise Unresolved(head)
                    text = None
                else:
                    text = self.engine.defined[key]
            else:
                try:
                    text = self.value(head)
                except Unresolved:
                    if not any(f.startswith("default:") or f == "absent" for f in filters):
                        raise
                    text = None
            has_default = any(f.startswith("default:") or f == "absent" for f in filters)
            for f in filters:
                op, _, arg = f.partition(":")
                if op == "absent":                     # a condition: holds only when the capture is missing
                    if text is not None:
                        raise Unresolved(head)
                    text = ""
                elif op == "default":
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
                elif op == "route_params":           # `{id:int}`, `{id?}`, `{*rest}` -> `{id}`, `{id}`, `{rest}`
                    text = re.sub(r"\{\*?(\w+)(?::[^}]*)?\??\}", r"{\1}", text)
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
    def __init__(self, g, root, pack, resolutions=None):
        self.g, self.root, self.pack = g, pathlib.Path(root), pack
        self.defined = {}
        self.unresolved = 0
        self.resolutions = resolutions if resolutions is not None else {}
        self.pending = []           # constructs an ask rule matched with no current resolution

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
                    m = Match(self, tag, rel, path, captures)
                    if rule.get("where") and not m.passes(rule["where"]):
                        continue
                    if rule.get("extract"):
                        m.extract(rule["extract"])
                    if rule.get("ask"):
                        self.resolve(m, rule["ask"], captures)
                    else:
                        self.apply(m, rule["emit"])
        return self

    def resolve(self, m, ask, captures):
        """ADR-0102: apply the recorded answer for this construct, provisional until confirmed; else it's pending."""
        nodes = captures.get("construct") or [n for ns in captures.values() for n in ns]
        start = min(nodes, key=lambda n: n.start_byte)
        end = max(nodes, key=lambda n: n.end_byte)
        text = m.path.read_bytes()[start.start_byte:end.end_byte].decode("utf-8", "replace")
        key = f"{m.rule}@{m.rel}:{start.start_point[0] + 1}"
        digest = hashlib.sha256(text.encode()).hexdigest()
        rec = self.resolutions.get(key)
        if not rec or rec.get("hash") != digest:
            self.pending.append({"key": key, "hash": digest, "rule": m.rule, "file": m.rel,
                                 "line": start.start_point[0] + 1, "question": ask["question"], "code": text,
                                 "stale": bool(rec)})
            return
        answer, confirmed = rec.get("answer") or {}, rec.get("confirmed_by")
        provisional = not confirmed
        try:
            method = m.value("method")
        except Unresolved:
            self.unresolved += 1
            return
        if answer.get("handler"):                  # a registration (a route table): link the action it names
            method = next((n["id"] for n in self.g.nodes.values()
                           if n.get("type") in ("method", "function") and n.get("name") == answer["handler"]), None)
            if method is None:
                self.unresolved += 1               # a handler the graph doesn't have: never invented
                return
        note = f"resolution {key}" + ("" if provisional else f", confirmed by {confirmed}")
        if answer.get("kind") == "endpoint" and answer.get("route"):
            verb = (answer.get("http_method") or "GET").upper()
            ep = self.g.node("endpoint", m.rel, f"{verb} {answer['route']}", m.rule, summary=f"endpoint ({note})",
                             line=start.start_point[0] + 1)
            if provisional:
                self.g.nodes[ep]["provisional"] = True
            self.link(ep, method, "routes", m.rule, provisional, note)
        tables = {n["name"]: n["id"] for n in self.g.nodes.values() if n.get("type") == "table"}
        for etype, names in (("reads_from", answer.get("reads") or []), ("writes_to", answer.get("writes") or [])):
            for name in names:
                if name in tables:
                    self.link(method, tables[name], etype, m.rule, provisional, note)
                else:
                    self.unresolved += 1          # a table the graph doesn't have: never invented

    def link(self, source, target, etype, rule, provisional, note):
        before = len(self.g.doc["edges"])
        self.g.edge(source, target, etype, rule, description=note)
        if provisional and len(self.g.doc["edges"]) > before:
            self.g.doc["edges"][-1]["provisional"] = True

    def apply(self, m, steps):
        for step in steps:
            kind, spec = next(iter(step.items()))
            if spec.get("if"):                      # a condition, not a link: unmet means skipped, not unresolved
                try:
                    m.fill(spec["if"])
                except Unresolved:
                    continue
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


def load_resolutions(path):
    """{key: record} from a resolutions file (a list of records); none when it doesn't exist."""
    p = pathlib.Path(path) if path else None
    if not p or not p.is_file():
        return {}
    return {r["key"]: r for r in (yaml.safe_load(p.read_text(encoding="utf-8")) or []) if isinstance(r, dict)}


def save_resolutions(path, records):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(sorted(records.values(), key=lambda r: r["key"]), sort_keys=False, allow_unicode=True)
    p.write_text("# LLM-resolved graph links (ADR-0102): answered once, replayed by every graph build, provisional\n"
                 "# until `confirmed_by` names a recording, a characterization test or the operator.\n" + body,
                 encoding="utf-8")


def enrich(g, root, pack_path, resolutions_path=None):
    """Run a rule pack over the analysed folder; returns (unresolved steps, pending ask constructs)."""
    e = Engine(g, root, load(pack_path), load_resolutions(resolutions_path)).run()
    return e.unresolved, e.pending


PROMPT = """You classify one piece of code for a migration's code graph. Answer with ONE JSON object and nothing
else, matching this JSON schema:

{schema}

- kind: what this code is: an HTTP `endpoint` (give `route` and `http_method`), a `page`, a `table`, or `none`.
- handler: when the code only registers the endpoint (a route table), the `Class.Method` that handles it.
- reads / writes: the names of the database tables (entity or table names) the code reads from or writes to.
- sources: URLs of the framework documentation you relied on. You may search the web to check the framework's
  behaviour. Leave it empty only when the code alone settles the answer.
- confidence: 0 to 1.

Question: {question}
File: {file}, line {line}

```
{code}
```
"""


def parse_answer(text):
    """The last JSON object in a model reply, validated against RESOLUTION_SCHEMA; raises ValueError."""
    import jsonschema
    for m in reversed(list(re.finditer(r"\{.*\}", text, re.S))):
        try:
            answer = json.loads(m.group(0))
        except ValueError:
            continue
        errors = sorted(jsonschema.Draft202012Validator(RESOLUTION_SCHEMA).iter_errors(answer), key=str)
        if errors:
            raise ValueError(f"the answer doesn't match the schema: {errors[0].message}")
        return answer
    raise ValueError("no JSON object in the answer")


def ask_copilot(question, model=None, token_env="COPILOT_GITHUB_TOKEN"):
    """One question to a model through the Copilot SDK, as understand.py talks to it; returns (reply, model)."""
    import asyncio
    import os

    async def go():
        from copilot import CopilotClient
        from copilot.session import PermissionHandler
        replies = []
        async with CopilotClient(github_token=os.environ.get(token_env) or None) as client:
            session = await client.create_session(on_permission_request=PermissionHandler.approve_all,
                                                  **({"model": model} if model else {}))
            session.on(lambda ev: replies.append(getattr(getattr(ev, "data", None), "content", None) or ""))
            try:
                await session.send_and_wait(question, timeout=600)
            finally:
                await session.disconnect()
        return "\n".join(r for r in replies if isinstance(r, str))
    return asyncio.run(go()), model or "default"


def ask_pending(pending, resolutions, asker=ask_copilot, model=None):
    """Ask each pending construct once and record the schema-valid answers; returns the keys that failed."""
    failed = []
    for p in pending:
        prompt = PROMPT.format(schema=json.dumps(RESOLUTION_SCHEMA, indent=2), question=p["question"],
                               file=p["file"], line=p["line"], code=p["code"])
        try:
            reply, used = asker(prompt, model=model)
            answer = parse_answer(reply)
        except Exception as exc:              # noqa: BLE001 (SDK, network and schema errors alike)
            failed.append((p["key"], str(exc)))
            continue
        resolutions[p["key"]] = {"key": p["key"], "hash": p["hash"], "file": p["file"], "line": p["line"],
                                 "rule": p["rule"], "question": p["question"], "answer": answer,
                                 "model": used, "asked": datetime.date.today().isoformat(),
                                 "sources": answer.get("sources", []), "confirmed_by": None}
    return failed


def confirm_from_recordings(records, folder):
    """ADR-0102: confirm each unconfirmed endpoint resolution a recorded legacy exchange exercises (its method and
    path match the answer's). Returns the keys it confirmed. Reads and writes don't get confirmed this way: a
    recording shows the request happened, not which tables it touched."""
    import enrich_graph
    import stack_gaps
    reqs = stack_gaps.recorded_requests(folder)
    done = []
    for key, rec in records.items():
        a = rec.get("answer") or {}
        if rec.get("confirmed_by") or a.get("kind") != "endpoint" or not a.get("route"):
            continue
        ep = [((a.get("http_method") or "GET").upper(), a["route"], key)]
        hit = next((where for (verb, path), where in sorted(reqs.items())
                    if enrich_graph.match_endpoints(path, verb, ep)), None)
        if hit:
            rec["confirmed_by"] = f"recording:{hit}"
            done.append(key)
    return done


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
    ap.add_argument("--resolutions", help="the recorded answers for the pack's ask rules (ADR-0102)")
    ap.add_argument("--ask", action="store_true", help="ask a model each pending construct once and record the "
                    "answers in --resolutions (needs the Copilot SDK; never run by a graph build)")
    ap.add_argument("--model")
    ap.add_argument("--confirm-from", metavar="RECORDINGS_DIR", help="confirm the endpoint resolutions the recorded "
                    "legacy exchanges exercise, in --resolutions (ADR-0102)")
    a = ap.parse_args(argv)
    if a.confirm_from:
        if not a.resolutions:
            ap.error("--confirm-from updates --resolutions")
        records = load_resolutions(a.resolutions)
        done = confirm_from_recordings(records, a.confirm_from)
        save_resolutions(a.resolutions, records)
        for key in done:
            print(f"  confirmed: {key}: {records[key]['confirmed_by']}")
        print(f"confirmed {len(done)} resolution(s) from {a.confirm_from}")
    if a.ask and not a.resolutions:
        ap.error("--ask records into --resolutions")
    doc = json.loads(pathlib.Path(a.graph).read_text(encoding="utf-8")) if a.graph else {"nodes": [], "edges": []}
    g = enrich_graph.Graph(doc)
    try:
        unresolved, pending = enrich(g, a.root, a.pack, a.resolutions)
    except RulePackError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if a.ask and pending:
        records = load_resolutions(a.resolutions)
        failed = ask_pending(pending, records, model=a.model)
        save_resolutions(a.resolutions, records)
        for key, why in failed:
            print(f"  not resolved: {key}: {why}", file=sys.stderr)
        print(f"asked {len(pending)}, recorded {len(pending) - len(failed)} in {a.resolutions}")
        g = enrich_graph.Graph(json.loads(pathlib.Path(a.graph).read_text(encoding="utf-8")) if a.graph
                               else {"nodes": [], "edges": []})
        doc = g.doc
        unresolved, pending = enrich(g, a.root, a.pack, a.resolutions)
    for p in pending:
        print(f"  pending: {p['key']}{' (code changed since it was answered)' if p['stale'] else ''}")
    by_rule = collections.Counter(t for n in doc["nodes"] for t in n.get("tags", [])[1:])
    by_rule.update(e["description"].split(" ")[0].split(":", 1)[1] for e in doc["edges"]
                   if e.get("description", "").startswith("afs-enriched:"))
    for rule, count in sorted(by_rule.items()):
        print(f"  {rule}: {count}")
    summary = " ".join(f"{k.replace(':', '_')}={v}" for k, v in sorted(g.added.items()))
    provisional = sum(1 for e in doc["edges"] if e.get("provisional"))
    print(f"AFS-RESULT gate=graph-rules pack={pathlib.Path(a.pack).stem} unresolved={unresolved} "
          f"pending={len(pending)} provisional_edges={provisional} {summary}".rstrip())
    return 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
