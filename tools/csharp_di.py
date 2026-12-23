"""C# dependency injection as graph `calls` edges (the `csharp-di` enricher, M7).

A function or controller rarely touches the database itself: it receives a service through its constructor and
calls it. In C# 12 that's often a primary constructor (`class BooksFunctions(BookQueries queries)`). The language
graph doesn't follow the parameter's type, so the slice's endpoints had no path to the table their queries read
(stand-in BCR-102), though the code is the ordinary shape. Java has the same wiring through `@Inject` fields
(`cdi-inject`) and Python through injected instances; this is C#'s.

For every class in the repository's `*.cs` files (bin/obj skipped):
1. **Injected members**, each with its type: primary-constructor parameters, constructor parameters, and fields and
   properties. Generic arguments and `?` are dropped from the type.
2. **Calls through them**, in each method: `x.M(...)`, `this.x.M(...)` and `_x.M(...)`.
3. **The callee:** method `M` of the class named like the member's type. For an interface, it's `M` of every class
   that lists the interface as a base.
4. **An edge, caller method `calls` callee method.** Nodes follow the rule engine's convention (`Class.Method` in
   its file), so they meet the nodes the azure-functions, aspnet-mvc5 and efcore rule packs make.

Framework types the repository doesn't declare (ILogger<T>, HttpClient) resolve to nothing and add nothing.
"""
import pathlib

import graph_rules

RULE = "csharp-di/injected-call"


def _type_name(node):
    """`BookQueries`, `IBookStore`; generics, `?` and namespaces dropped."""
    if node is None:
        return None
    if node.type == "nullable_type":
        return _type_name(node.children[0])
    if node.type == "generic_name":
        return node.children[0].text.decode()
    if node.type == "qualified_name":
        return _type_name(node.child_by_field_name("name"))
    if node.type == "primary_constructor_base_type":          # `: DbContext(options)`
        return _type_name(node.children[0]) if node.children else None
    return node.text.decode() if node.type in ("identifier", "predefined_type") else None


def _walk(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.children))


def _members(cls):
    """{member name: type name} for a class: primary-constructor and constructor parameters, fields, properties."""
    out = {}
    params = [c for c in cls.children if c.type == "parameter_list"]          # primary constructor
    body = cls.child_by_field_name("body")
    for decl in (body.children if body is not None else []):
        if decl.type == "constructor_declaration":
            params.append(decl.child_by_field_name("parameters"))
        elif decl.type == "field_declaration":
            var = next((c for c in decl.children if c.type == "variable_declaration"), None)
            ty = _type_name(var.child_by_field_name("type")) if var is not None else None
            for d in (var.children if var is not None else []):
                if d.type == "variable_declarator" and ty:
                    out[graph_rules.name_of(d) or d.children[0].text.decode()] = ty
        elif decl.type == "property_declaration":
            ty = _type_name(decl.child_by_field_name("type"))
            if ty and graph_rules.name_of(decl):
                out[graph_rules.name_of(decl)] = ty
    for plist in params:
        for p in (plist.children if plist is not None else []):
            if p.type == "parameter":
                ty, name = _type_name(p.child_by_field_name("type")), p.child_by_field_name("name")
                if ty and name is not None:
                    out[name.text.decode()] = ty
    return out


def _receiver(access):
    """The member a call goes through: `x` in `x.M()` and in `this.x.M()`."""
    target = access.child_by_field_name("expression")
    if target is None:
        return None
    if target.type == "identifier":
        return target.text.decode()
    if target.type == "member_access_expression":
        inner = target.child_by_field_name("expression")
        if inner is not None and inner.type in ("this", "this_expression"):
            name = target.child_by_field_name("name")
            return name.text.decode() if name is not None else None
    return None


def _node(g, rel, qual, ts_node):
    for n in g.nodes.values():
        if n.get("filePath") == rel and n.get("name") == qual and n.get("type") in ("method", "function"):
            return n["id"]
    return g.node("method", rel, qual, RULE, line=ts_node.start_point[0] + 1)


def enrich(g, root):
    ts, lang = graph_rules.language("c_sharp")
    parser = ts.Parser(lang)
    root = pathlib.Path(root)
    trees = [(rel, parser.parse(p.read_bytes()).root_node) for p, rel in graph_rules.source_files(root, ["**/*.cs"])]
    classes, implementers = {}, {}          # type name -> [(rel, class node)]; interface -> [class names]
    for rel, tree in trees:
        for n in _walk(tree):
            if n.type in ("class_declaration", "record_declaration", "struct_declaration", "interface_declaration"):
                name = graph_rules.name_of(n)
                if not name:
                    continue
                classes.setdefault(name, []).append((rel, n))
                bases = next((c for c in n.children if c.type == "base_list"), None)
                for b in (bases.children if bases is not None else []):
                    base = _type_name(b)
                    if base:
                        implementers.setdefault(base, []).append(name)

    def methods_named(type_name, method, seen=()):
        found = []
        for rel, cls in classes.get(type_name, []):
            body = cls.child_by_field_name("body")
            for d in (body.children if body is not None else []):
                if d.type == "method_declaration" and graph_rules.name_of(d) == method \
                        and cls.type != "interface_declaration":
                    found.append((rel, f"{type_name}.{method}", d))
        for impl in implementers.get(type_name, []):
            if impl not in seen:
                found += methods_named(impl, method, (*seen, type_name))
        return found

    edges = 0
    for rel, tree in trees:
        for cls in _walk(tree):
            if cls.type not in ("class_declaration", "record_declaration", "struct_declaration"):
                continue
            members = _members(cls)
            if not members:
                continue
            cname = graph_rules.name_of(cls)
            body = cls.child_by_field_name("body")
            for meth in (body.children if body is not None else []):
                if meth.type != "method_declaration" or not graph_rules.name_of(meth):
                    continue
                caller = None
                for n in _walk(meth):
                    if n.type != "invocation_expression":
                        continue
                    fn = n.child_by_field_name("function")
                    if fn is None or fn.type != "member_access_expression":
                        continue
                    member = _receiver(fn)
                    called = fn.child_by_field_name("name")
                    if member not in members or called is None:
                        continue
                    for crel, qual, cnode in methods_named(members[member], called.text.decode()):
                        caller = caller or _node(g, rel, f"{cname}.{graph_rules.name_of(meth)}", meth)
                        before = len(g.edge_keys)
                        g.edge(caller, _node(g, crel, qual, cnode), "calls", RULE,
                               description=f"{member}.{called.text.decode()} (injected {members[member]})")
                        edges += len(g.edge_keys) - before
    return edges
