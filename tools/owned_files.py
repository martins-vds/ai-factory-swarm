"""A role's own files, as its finish check last saw them (ADR-0111).

A session writes only its own role's files (afs-migration-contract). Commits don't say which role made them, and a
local orchestrator runs the agents it dispatches in its own process, so in M7 the orchestrator edited the
Planner's plan and return after the Planner had finished (stand-in #128), and nothing could tell.

So the evidence is what each role's finish check saw. When `afs-finish-check` passes, it records `owned`: the
git blob of each file this branch changed that the role owns. A later change to one of those files needs a later
passing check that records the new content; otherwise `check_return_contract.py` fails the PR. The fix is always
the same: send the file back to the role that owns it.

Owned by a role:
  every role      its return (`.migration/returns/<ticket>.<role>.yaml`) and handoff (`.migration/handoffs/<ticket>.md`)
  afs-planner     `.migration/plan/`, `.migration/slices/`
  afs-characterizer `.migration/spec/`, `.migration/characterization/requests/`
  afs-analyst     `.migration/risk-map/`

A file the base branch already has with the same content (merged in from it) isn't a change. A file no passing
check ever recorded makes no claim: without that evidence, the rule can't say who wrote it.

The records are written in the session, so CI checks what it can re-derive (record_problems, M7): a PR may only
append finish-check entries, never edit or drop ones its base has, so the history the rule reads can't be rewritten.
Only the latest entry per file counts, and `problems` already requires it to match the PR's head, so re-hashing older
entries proves nothing (it only flags honest records of a check that ran before a later edit). What no CI check can
prove is which role wrote an entry: a session's own writes can't, short of a signed session identity.
"""
import json
import pathlib
import subprocess

ROLE_DIRS = {
    "afs-planner": (".migration/plan/", ".migration/slices/"),
    "afs-characterizer": (".migration/spec/", ".migration/characterization/requests/"),
    "afs-analyst": (".migration/risk-map/",),
}
RECORDS = ".migration/evidence/finish-check"


def owns(path, ticket, role):
    return (path in (f".migration/returns/{ticket}.{role}.yaml", f".migration/handoffs/{ticket}.md")
            or path.startswith(ROLE_DIRS.get(role, ())))


def blob(path, root="."):
    r = subprocess.run(["git", "-C", str(root), "hash-object", "--", path], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def fingerprint(ticket, role, changed, root="."):
    """{path: blob} of the files this session changed that its role owns, as they are now."""
    out = {}
    for path in changed:
        if owns(path, ticket, role) and (pathlib.Path(root) / path).is_file():
            out[path] = blob(path, root)
    return out


def _git(root, *args):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def _blob_at(root, ref, path):
    return _git(root, "rev-parse", "--verify", "--quiet", f"{ref}:{path}").strip() or None


def records(root=".", ref="HEAD"):
    """Every passing finish check committed at `ref`, oldest first: (at, role, ticket, owned)."""
    out = []
    for name in _git(root, "ls-tree", "-r", "--name-only", ref, "--", RECORDS).splitlines():
        try:
            runs = json.loads(_git(root, "show", f"{ref}:{name}") or "[]")
        except ValueError:
            continue
        for run in runs if isinstance(runs, list) else []:
            if isinstance(run, dict) and run.get("owned") and run.get("decision") in ("allow", "pass") \
                    and not run.get("findings"):
                out.append((run.get("at") or "", run.get("role"), run.get("ticket"), run["owned"]))
    return sorted(out, key=lambda r: r[0])


def problems(base, head="HEAD", root="."):
    """Owned files this PR changed after their role's last passing finish check, with what to do."""
    changed = [p for p in _git(root, "diff", "--name-only", f"{base}...{head}").splitlines() if p]
    latest = {}
    for at, role, ticket, owned in records(root, head):
        for path, sha in owned.items():
            latest[path] = (at, role, ticket, sha)
    out = []
    for path in changed:
        if path not in latest:
            continue
        at, role, ticket, sha = latest[path]
        now = _blob_at(root, head, path)
        if now is None or now == sha or now == _blob_at(root, base, path):
            continue
        out.append(f"`{path}` changed after {role}'s finish check passed on {ticket} ({at}), and no later check "
                   f"by {role} saw the change. A session writes only its own role's files: revert the change and "
                   f"send it back to {role} (a continuation of {ticket}) (ADR-0111).")
    return out


def _entries(text):
    try:
        runs = json.loads(text or "[]")
    except ValueError:
        return None
    return runs if isinstance(runs, list) else None


def record_problems(base, head="HEAD", root="."):
    """Finish-check record files this PR edits instead of appending to (module docstring)."""
    out = []
    names = [n for n in _git(root, "diff", "--name-only", f"{base}...{head}", "--", RECORDS).splitlines()
             if n.endswith(".json")]
    fork = _git(root, "merge-base", base, head).strip() or base   # where the branch left `base` (WSL on #449)
    for name in names:
        before = _entries(_git(root, "show", f"{fork}:{name}")) if _blob_at(root, fork, name) else []
        after = _entries(_git(root, "show", f"{head}:{name}")) if _blob_at(root, head, name) else []
        if after is None:
            out.append(f"`{name}` isn't a JSON list of finish-check entries")
        elif before is not None and after[:len(before)] != before:
            out.append(f"`{name}` edits or drops finish-check entries its base already has. Records are append-only: "
                       "a session adds an entry by re-running afs-finish-check, never rewrites one (ADR-0111)")
    return out
