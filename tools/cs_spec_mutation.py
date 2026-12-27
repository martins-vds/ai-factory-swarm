"""C# mutants killed by the customer spec alone (ADR-0063 amendment): afs-mutation --spec for .cs files.

Stryker.NET kills its mutants with `dotnet test`, and the customer spec runs against a separately started host (the
HTTP adapter, ADR-0105), so Stryker can't run it. This driver makes the mutants itself, from the C# syntax tree
(tree-sitter-c-sharp, which the harness already installs), one source edit at a time, and runs `afs-spec run` on each:
the adapter builds the target and starts the host as for any spec run.

Mutators (a subset of Stryker.NET's, with its names):
  Equality      ==  <-> !=          Relational  <  -> >=,  <= -> >,  >  -> <=,  >= -> <
  Logical       &&  <-> ||          Arithmetic  +  <-> -,  *  <-> /,  %  -> *
  Boolean       true <-> false      Negation    !x -> x
  String        "text" -> ""  (never inside an attribute: a route or function name, which only breaks the wiring)

A mutant is **killed** when the spec run fails (a case fails), **survived** when it passes, and **skipped** when the
target doesn't build or the host doesn't start with it (no spec result: a compile error, as Stryker counts it). The
file is restored after every mutant, whatever happens.

Each mutant builds the target and starts the host (tens of seconds), so a run takes `max_mutants` evenly spread over
the mutants found, in a fixed order: the same code gives the same sample. The score is a report, never a gate.
"""
import os
import pathlib
import re
import subprocess
import sys
import time

SWAPS = {"==": ["!="], "!=": ["=="], "<": [">="], "<=": [">"], ">": ["<="], ">=": ["<"],
         "&&": ["||"], "||": ["&&"], "+": ["-"], "-": ["+"], "*": ["/"], "/": ["*"], "%": ["*"]}
NAMES = {"==": "Equality", "!=": "Equality", "<": "Relational", "<=": "Relational", ">": "Relational",
         ">=": "Relational", "&&": "Logical", "||": "Logical", "+": "Arithmetic", "-": "Arithmetic",
         "*": "Arithmetic", "/": "Arithmetic", "%": "Arithmetic"}
SPEC_RESULT = re.compile(r"AFS-RESULT gate=spec cases=(\d+) failed=(\d+)")


def _parser():
    import tree_sitter
    import tree_sitter_c_sharp
    return tree_sitter.Parser(tree_sitter.Language(tree_sitter_c_sharp.language()))


def _inside(node, types):
    p = node.parent
    while p is not None:
        if p.type in types:
            return True
        p = p.parent
    return False


def mutants(source: bytes, path="?"):
    """[(start, end, replacement, line, mutator, original)] for one C# file, in source order."""
    tree = _parser().parse(source)
    out = []

    def add(node, replacement, mutator):
        out.append((node.start_byte, node.end_byte, replacement, node.start_point[0] + 1, mutator,
                    source[node.start_byte:node.end_byte].decode(errors="replace")))

    def walk(n):
        if n.type == "binary_expression":
            op = n.child_by_field_name("operator")
            if op is not None and op.type in SWAPS and not _string_concat(n, op, source):
                for rep in SWAPS[op.type]:
                    add(op, rep.encode(), NAMES[op.type])
        elif n.type == "boolean_literal":
            text = source[n.start_byte:n.end_byte]
            add(n, b"false" if text == b"true" else b"true", "Boolean")
        elif n.type == "prefix_unary_expression" and n.children and n.children[0].type == "!":
            operand = n.children[-1]
            add(n, source[operand.start_byte:operand.end_byte], "Negation")
        elif n.type == "string_literal" and n.end_byte - n.start_byte > 2 \
                and not _inside(n, {"attribute_list", "attribute", "interpolated_string_expression"}):
            add(n, b'""', "String")
        for c in n.children:
            walk(c)

    walk(tree.root_node)
    return out


def _string_concat(node, op, source):
    """`"a" + b`: Arithmetic on a string concatenation only makes a compile error; leave it out."""
    if op.type != "+":
        return False
    return any(c.type in ("string_literal", "interpolated_string_expression") for c in node.children)


def sample(items, limit):
    """`limit` items evenly spread over `items`, in order (all of them when there are fewer)."""
    if limit <= 0 or len(items) <= limit:
        return list(items)
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


def classify(code, output):
    """killed, survived or skipped, from one spec run's exit and output."""
    m = SPEC_RESULT.search(output or "")
    if not m:
        return "skipped"                      # no spec result: the build or the host failed with this mutant
    return "killed" if int(m[2]) > 0 or code != 0 else "survived"


def run(paths, command, max_mutants=20, env=None, timeout=900, out=sys.stdout):
    """(killed, survived, skipped, locations, diffs) over the sampled mutants of `paths` (repo-relative .cs)."""
    found = []
    for p in paths:
        src = pathlib.Path(p).read_bytes()
        found += [(p, *m) for m in mutants(src, p)]
    chosen = sample(found, max_mutants)
    print(f"afs-mutation: {len(found)} C# mutant(s) in {len(paths)} file(s); running {len(chosen)} against the spec",
          file=out, flush=True)
    killed = survived = skipped = 0
    locations, diffs = [], {}
    for i, (p, start, end, rep, line, mutator, original) in enumerate(chosen, 1):
        path = pathlib.Path(p)
        original_bytes = path.read_bytes()
        t0 = time.time()
        try:
            path.write_bytes(original_bytes[:start] + rep + original_bytes[end:])
            try:
                r = subprocess.run(command, capture_output=True, text=True, env=env, timeout=timeout)
                verdict = classify(r.returncode, r.stdout + r.stderr)
            except subprocess.TimeoutExpired:
                verdict = "killed"            # a hung host is a behaviour the spec noticed (Stryker: Timeout)
        finally:
            path.write_bytes(original_bytes)
        loc = f"{p}:{line} {mutator}"
        print(f"  [{i}/{len(chosen)}] {verdict:8} {loc}: {original!r} -> {rep.decode(errors='replace')!r} "
              f"({time.time() - t0:.0f}s)", file=out, flush=True)
        if verdict == "killed":
            killed += 1
        elif verdict == "survived":
            survived += 1
            locations.append(loc)
            diffs[loc] = f"- {original}\n+ {rep.decode(errors='replace')}"
        else:
            skipped += 1
    return killed, survived, skipped, locations, diffs
