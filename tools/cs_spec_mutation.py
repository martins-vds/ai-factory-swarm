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

First the unmutated spec runs once: it must pass, and its time sets each mutant's timeout (3x, at least 10 minutes).
A mutant is **killed** when the spec run fails (a case fails) or times out, **survived** when it passes, and
**skipped** when the target doesn't build or the host doesn't start with it (no spec result: a compile error, as
Stryker counts it). Each spec run is its own process group; on a timeout the group is killed, the host included,
and the port must be free before the next mutant. The file is restored after every mutant; a run killed outright
leaves the original beside it (`<file>.afs-spec-mutation`), and the next run restores it first.

Each mutant builds the target and starts the host (tens of seconds), so a run takes `max_mutants` evenly spread over
the mutants found, in a fixed order: the same code gives the same sample. The score is a report, never a gate.
"""
import json
import os
import pathlib
import re
import signal
import socket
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
    """`"a" + b + c`: Arithmetic on a string concatenation only makes a compile error; leave it out. The chain
    parses left-nested (`("a" + b) + c`), so walk down the left operands (WSL review of #420)."""
    if op.type != "+":
        return False
    n = node
    while n is not None and n.type == "binary_expression":
        if any(c.type in ("string_literal", "interpolated_string_expression") for c in n.children):
            return True
        left = n.child_by_field_name("left")
        lop = left.child_by_field_name("operator") if left is not None and left.type == "binary_expression" else None
        n = left if lop is not None and lop.type == "+" else None
    return False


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


class SpecError(Exception):
    """Why a spec mutation run stopped: `kind` is `baseline` (the unmutated spec fails) or `port` (a host still holds
    the serve port after a run)."""

    def __init__(self, message, kind="baseline"):
        super().__init__(message)
        self.kind = kind


def serve_port(conf_path=".migration/harness/serve.json"):
    try:
        return int(json.loads(pathlib.Path(conf_path).read_text(encoding="utf-8")).get("port") or 0) or None
    except (OSError, ValueError, TypeError):
        return None


def port_free(port, wait=60):
    """Wait until nothing listens on `port` (the last run's host is gone); False if it never frees."""
    if not port:
        return True
    deadline = time.time() + wait
    while time.time() < deadline:
        if not any(_listening(family, addr, port) for family, addr in
                   ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"))):
            return True                   # neither IPv4 nor IPv6 loopback answers (a host may bind only one)
        time.sleep(1)
    return False


def _listening(family, addr, port):
    try:
        with socket.socket(family) as sock:
            sock.settimeout(1)
            return sock.connect_ex((addr, port)) == 0
    except OSError:                       # no IPv6 on this machine
        return False


def spec_run(command, env, timeout, port):
    """(exit code or None on timeout, output). The run is its own process group, and on a timeout the whole group is
    killed, the host included (afs_serve starts it in a new session, and a killed afs-spec never reaches its teardown):
    a leftover host on the port would answer the next mutant's spec run (WSL review of #420)."""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                            start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        with _quiet():
            os.killpg(proc.pid, signal.SIGTERM)
        time.sleep(5)
        with _quiet():
            os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
        code = None
    _kill_port_holders(port)
    if not port_free(port):
        raise SpecError(f"port {port} is still in use after a spec run; stopping rather than test against a stale host",
                        kind="port")
    return code, output


class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return exc[0] in (ProcessLookupError, PermissionError)


def _kill_port_holders(port):
    """A host that left its own session behind (Core Tools' worker): stop whatever still listens on the port."""
    if not port or port_free(port, wait=2):
        return
    if _has("fuser"):
        subprocess.run(["fuser", "-k", f"{port}/tcp"], capture_output=True, text=True)
        return
    for pid in _listeners(port):                 # no fuser (psmisc): find the listening socket's process in /proc
        with _quiet():
            os.kill(pid, signal.SIGKILL)


def _listeners(port):
    """PIDs with a socket listening on `port` (Linux /proc: the socket inode, then whose fd links to it)."""
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = pathlib.Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            cols = line.split()
            if len(cols) > 9 and cols[3] == "0A" and int(cols[1].rsplit(":", 1)[1], 16) == port:   # 0A: LISTEN
                inodes.add(cols[9])
    pids = set()
    for proc in pathlib.Path("/proc").glob("[0-9]*"):
        try:
            for fd in (proc / "fd").iterdir():
                link = os.readlink(fd)
                if link.startswith("socket:[") and link[8:-1] in inodes:
                    pids.add(int(proc.name))
                    break
        except OSError:
            continue
    return pids


def _has(tool):
    from shutil import which
    return which(tool) is not None


MARK = ".afs-spec-mutation"


def run(paths, command, max_mutants=20, env=None, timeout=None, out=sys.stdout, budget_minutes=None):
    """(killed, survived, skipped, locations, diffs) over the sampled mutants of `paths` (repo-relative .cs).
    First the unmutated spec runs once: it must pass (no score against a failing spec), and its time sets each
    mutant's timeout (3x, at least 10 minutes) unless `timeout` is given."""
    for p in paths:                       # a run killed mid-mutant (SIGKILL: no `finally`) leaves its original here
        orig = pathlib.Path(f"{p}{MARK}")
        if orig.exists():
            pathlib.Path(p).write_bytes(orig.read_bytes())
            orig.unlink()
            print(f"afs-mutation: restored {p}, left mutated by an interrupted run", file=out, flush=True)
    found = []
    for p in paths:
        src = pathlib.Path(p).read_bytes()
        found += [(p, *m) for m in mutants(src, p)]
    chosen = sample(found, max_mutants)
    port = serve_port()
    t0 = time.time()
    code, output = spec_run(command, env, timeout or 7200, port)
    baseline = time.time() - t0
    if classify(code if code is not None else 1, output) != "survived":
        raise SpecError("the unmutated spec doesn't pass, so its mutants can't be scored:\n"
                        + "\n".join((output or "").splitlines()[-15:]))
    timeout = timeout or max(600, int(3 * baseline))
    print(f"afs-mutation: {len(found)} C# mutant(s) in {len(paths)} file(s); running {len(chosen)} against the spec. "
          f"The unmutated spec passed in {baseline:.0f}s, so each mutant's timeout is {timeout}s, and a run whose "
          f"mutants all survive takes about {len(chosen) * baseline / 60:.0f} minutes", file=out, flush=True)
    estimate = len(chosen) * baseline / 60
    if budget_minutes and estimate > budget_minutes:
        # M7 stand-in #315: a slice Auditor's cloud session started a ~380-minute run and was cut off mid-way
        raise SpecError(f"the run would take about {estimate:.0f} minutes, over this session's budget of "
                        f"{budget_minutes} (AFS_SPEC_MUTATION_BUDGET_MINUTES); it wasn't started. The operator "
                        f"dispatches the AFS spec mutation report workflow (afs-spec-mutation.yml) instead, and its "
                        f"AFS-RESULT line is quoted", kind="over-budget")
    killed = survived = skipped = 0
    locations, diffs = [], {}
    for i, (p, start, end, rep, line, mutator, original) in enumerate(chosen, 1):
        path = pathlib.Path(p)
        original_bytes = path.read_bytes()
        mark = pathlib.Path(f"{p}{MARK}")
        t0 = time.time()
        try:
            mark.write_bytes(original_bytes)
            path.write_bytes(original_bytes[:start] + rep + original_bytes[end:])
            code, output = spec_run(command, env, timeout, port)
            # a hung run is a behaviour the spec noticed (Stryker: Timeout); its host was stopped with it
            verdict = "killed" if code is None else classify(code, output)
        finally:
            path.write_bytes(original_bytes)
            mark.unlink(missing_ok=True)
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
