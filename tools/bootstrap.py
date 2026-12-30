#!/usr/bin/env python3
"""Install AI Factory Swarm into a target repository (Phase 1, ADR-0003/0008/0012/0015).

Usage:
  bootstrap.py --target <dir> --profile <profile.yaml> --capabilities <capabilities.yaml>
               [--stack-pack stacks/<pack>.json ...] [--create-gap-issues] [--offline]
  Stack packs are selected from the profile's source.stacks and target.stacks (ADR-0100); --stack-pack adds one.

<dir> is a clone of the target repo; bootstrap writes files there and never commits. Review the diff
and open it as the setup PR. What it writes:

  .migration/source.lock, profile.yaml, capabilities.yaml, ledger/   migration state (validated)
  .migration/harness/tools/, schemas/, patches/, installed.json        pinned harness tools
  .github/agents/afs-*.agent.md                                        role agents
  .agents/skills/<name>/                                               built-in menu + stack pack, pinned (ADR-0114)
  .claude/skills/<name> -> ../../.agents/skills/<name>                 a relative link per harness skill, for Claude Code
  .github/hooks/rtk-rewrite.json                                       RTK hook (RTK's own file)
  .github/hooks/afs-cost.json, afs-finish.json                         cost record; finish check (ADR-0021, 0034)
  .github/copilot-instructions.md                                      harness block, then RTK block (upserted)
  .github/workflows/copilot-setup-steps.yml, afs-harness-check.yml,
                    afs-understand.yml, afs-acceptance.yml             generated workflows
  .gitignore                                                           .source/ and /.source, .migration/runs/, __pycache__/, *.afs-spec-mutation

Gap capabilities whose `ticket` is `new` become operator issues on the target repo
(`--create-gap-issues`, uses the `gh api` REST calls; set AFS_GH to use another executable). Without the flag, bootstrap
refuses to write a `new` ticket. Labels for the tracker are created with the same flag.

`--skip-private-sources` leaves out skills from sources the lock marks `private` (for CI without access).
`--offline` skips skills fetched from upstream (harness and vendored skills only); use it for local
dry runs, never for the setup PR. Needs git, network access to GitHub, jsonschema and pyyaml.
"""
import argparse
import contextlib
import datetime
import hashlib
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess

import sys
import tempfile
import uuid

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml")
except ImportError:
    pass
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import check_runtime  # noqa: E402
import check_installed  # noqa: E402
from afs_fetch import shallow_fetch  # noqa: E402
import validate  # noqa: E402

HARNESS_TOOLS = ["afs-run", "afs-crap", "stack_refresh.py", "close_gap_issues.py", "check_verified_merge.py", "validate.py", "check_plan.py", "afs-finish-check", "crap.py", "check_layers.py", "check_ui.py", "check_dispatch_paths.py", "afs-merge", "check_installed.py", "extract_slice.py", "check_graph.py",
                 "understand.py", "check_domain_coverage.py", "check_return_contract.py", "afs-mutation", "check_inputs.py",
                 "afs-services", "check_runtime.py", "check_graph_fresh.py", "check_recordings.py",
                 "enrich_graph.py", "graph_gate.py", "afs-cost-hook", "afs-costs",
                 "fog_rewalk.py", "check_slice_returns.py", "locks/graphify.lock",
                 "afs_trace.py", "gh_logs.py", "harness_coverage.py", "ticket_guard.py", "reconcile_epic.py", "check_stack_base.py", "afs-acceptance", "check_signoff.py", "afs-drill", "drills.json", "data_reconcile.py", "data_snapshot.py", "java/JdbcSnapshot.java", "preserve_graph.py", "afs-test-health", "afs-spec", "afs_spec_django.py", "afs_spec_stub.py", "afs-flaky", "afs-refactor-ticket", "afs-session-setup", "afs_sockets.py", "afs-source-copy", "check_entry_points.py", "afs-understand", "afs-gates", "afs-preflight", "check_pr_hygiene.py", "afs-record", "afs-orchestrate", "afs-quirk-open", "afs-gh", "afs_app_token.py", "afs-graph-query", "afs-read", "afs-where", "afs-dispatch-cloud", "align_domain.py", "afs_python.py", "afs_serve.py", "afs_spec_http.py", "afs_spec_capture.py", "owned_files.py", "afs-worker", "afs-worktree", "cs_spec_mutation.py", "afs-adopt", "adoption.py", "role_tickets.py", "quirk_draft.py"]
# afs-* tools that stay in the harness repo: the operator's dashboard and eval runner, and the worker's release
# packaging (the worker itself ships as `afs-worker`). Every other afs-* tool is installed (M7: afs-worktree wasn't,
# and the skill that named it pointed sessions at a missing tool).
HARNESS_ONLY = {"afs-dashboard", "afs-eval", "afs-worker.requirements.txt", "afs-worker.sh"}
HARNESS_TOOLS += ["graph_rules.py", "csharp_di.py", "stack_packs.py", "stack_gaps.py"] + sorted(f"rules/{p.name}" for p in (ROOT / "tools/rules").glob("*.yaml"))
COPILOT_CLI_VERSION = "1.0.105"   # spike M1-1
COPILOT_SDK_VERSION = "1.0.28"
PIP_PACKAGES = "jsonschema pyyaml lizard tree-sitter==0.25.2 tree-sitter-c-sharp==0.23.5"   # tree-sitter: C# layering (ADR-0100)
DEFAULT_PYTHON = "3.12"   # when the profile declares no python-X.Y stack
BOOTSTRAP_LOCK = ".afs-bootstrap.lock"
TRANSACTION_PREFIX = ".afs-bootstrap-txn-"
TRANSACTION_MARKER = ".afs-bootstrap-transaction"
TRANSACTION_MARKER_CONTENT = "AI Factory Swarm bootstrap transaction\n"
SKILLS_DIR = ".agents/skills"       # ADR-0114: Copilot and other agents read it; harness-owned, replaced whole
LINKS_DIR = ".claude/skills"        # ADR-0114: Claude Code reads it; one relative link per harness skill
RETIRED_SKILLS_DIR = ".github/skills"   # before ADR-0114; publishing it unstaged removes the old copy
PUBLISH_PATHS = (SKILLS_DIR, LINKS_DIR, RETIRED_SKILLS_DIR, ".github/agents", ".github/workflows", ".github/hooks",
                 ".github/copilot-instructions.md", ".gitignore", ".migration/source.lock",
                 ".migration/profile.yaml", ".migration/capabilities.yaml", ".migration/ledger",
                 ".migration/harness")
BLOCKS = {
    "afs": ("<!-- afs-instructions v", "<!-- /afs-instructions -->"),
    "rtk": ("<!-- rtk-instructions v", "<!-- /rtk-instructions -->"),
}
LABELS = [
    ("wayfinder:map", "5319e7", "Decision map for the migration (wayfinder)"),
    ("wayfinder:research", "c5def5", "Decision ticket: research"),
    ("wayfinder:prototype", "c5def5", "Decision ticket: prototype"),
    ("wayfinder:grilling", "c5def5", "Decision ticket: needs a human ruling (incl. quirks)"),
    ("wayfinder:task", "c5def5", "Decision ticket: task"),
    ("afs:slice", "5319e7", "Slice epic: closing it opens a fog re-walk task on the decision map (ADR-0022)"),
    ("ready-for-agent", "0e8a16", "Slice ticket an agent can claim"),
    ("afs:capability-gap", "d93f0b", "Capability gap found by bootstrap; blocks Phase 2"),
    # the worker labels (ADR-0080, ADR-0099): adding one is how an issue is sent to a worker, so they must exist on a
    # fresh repo (M7: `afs:worker:self-hosted` was missing on adopt, and labelling the ticket failed)
    ("afs:worker:local", "1d76db", "Send this ticket to a local worker (afs-worker)"),
    ("afs:worker:self-hosted", "1d76db", "Send this ticket to a self-hosted runner labelled afs-self-hosted"),
    ("afs:claimed", "fbca04", "A worker holds this ticket (see its afs:lease:* label)"),
    ("afs:delivered", "0e8a16", "A worker opened the PR for this ticket"),
    ("afs:handoff", "d93f0b", "A worker stopped and handed this ticket off; remove to retry"),
]


OPERATOR_CHECKLIST = [
    "Merge the setup PR before dispatching any Copilot session: setup steps run only from the default branch, "
    "while a branch's hooks are live, so a session based on the unmerged setup branch has no RTK and its "
    "pre-tool hook blocks every tool call (synthetic target, SY-01)",
    "Actions enabled: allow all actions and reusable workflows",
    "Workflow permissions: allow GitHub Actions to create and approve pull requests",
    "Copilot coding agent enabled for this repository",
    "Copilot PR workflow runs: keep Require approval for workflow runs on (ADR-0039 default) and approve each push "
    "after checking its .github/ changes; turning it off needs ADR-0039's mitigations (the AFS GitHub App installed only on targets, "
    "main protected, read-only default workflow permissions)",
    "Stack refresh (ADR-0038, ADR-0084): the AFS GitHub App installed on this repository, with repository variable "
    "AFS_APP_CLIENT_ID and secret AFS_APP_PRIVATE_KEY (docs/operator-setup.md); without them the AFS stack refresh fails",
    "Public repo, or an Actions budget (Copilot sessions and CI use Actions minutes)",
    "Private source only: SOURCE_READ_TOKEN secret in Actions and in the `copilot` environment",
    "Dispatcher (L0 or you) has gh logged in as a user with write access",
    "Copilot firewall lets setup steps pull the compose images (add the registry to the allowlist if a session reports services DOWN)",
    "Sign-off: profile signoff.approvers names who approves slice sign-off PRs (ADR-0031); open those PRs from a login that isn't an approver",
    "Costs (optional): profile costs.billing names the account that pays for Copilot (user, organization or enterprise); BILLING_READ_TOKEN secret that can read that account's billing (docs/operator-setup.md, ADR-0021)",
    "Graph first: after this PR merges, run the afs-understand workflow (side=source) on main and merge its PR; graph_gate.py --side source --require-graph must pass before Phase 2 (ADR-0020)",
]


class BootstrapError(Exception):
    pass


class BootstrapLockError(BootstrapError):
    pass


# ---------- helpers ----------

def run(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, capture_output=True, **kw).stdout


def fetch(repo, commit, cache):
    """Shallow-fetch `repo` at `commit` once per run. Tests replace this function."""
    if (repo, commit) not in cache:
        d = pathlib.Path(tempfile.mkdtemp(prefix="afs-src-"))
        run(["git", "init", "-q", str(d)])
        shallow_fetch(d, repo, commit)
        run(["git", "-C", str(d), "checkout", "-q", "FETCH_HEAD"])
        cache[(repo, commit)] = d
    return cache[(repo, commit)]


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files_of(root, rel):
    base = root / rel
    if base.is_file():
        return {rel: sha256(base)}
    return {str(p.relative_to(root)): sha256(p) for p in sorted(base.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


def write(path, text, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mode:
        path.chmod(mode)


@contextlib.contextmanager
def bootstrap_lock(target):
    target = pathlib.Path(target).resolve()
    path = target / BOOTSTRAP_LOCK
    lock = {"pid": os.getpid(),
            "started_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "token": uuid.uuid4().hex}
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        try:
            owner = json.loads(path.read_text(encoding="utf-8"))
            pid = int(owner["pid"])
            if pid <= 0:
                raise ValueError("PID must be positive")
        except (OSError, ValueError, KeyError, TypeError):
            raise BootstrapLockError(
                f"bootstrap lock {path} exists but its owner cannot be read; verify no bootstrap is running "
                f"before removing it with: rm -f -- {shlex.quote(str(path))}") from exc
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            raise BootstrapLockError(
                f"stale bootstrap lock {path}: PID {pid} is not running; after confirming the target is idle, "
                f"clear it with: rm -f -- {shlex.quote(str(path))}; rerun bootstrap to recover any staged install"
            ) from exc
        except PermissionError:
            pass
        raise BootstrapLockError(
            f"bootstrap is already running for {target} (PID {pid}); wait for it to finish") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as lock_file:
            lock_file.write(json.dumps(lock) + "\n")
            lock_file.flush()
            os.fsync(lock_file.fileno())
        yield
    finally:
        try:
            owner = json.loads(path.read_text(encoding="utf-8"))
            if owner.get("token") == lock["token"]:
                path.unlink()
        except (FileNotFoundError, OSError, ValueError):
            pass


def _exists(path):
    return path.exists() or path.is_symlink()


def _remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif _exists(path):
        path.unlink()


def _save_transaction(path, transaction):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(transaction, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def _load_transaction(journal):
    try:
        transaction = json.loads(journal.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BootstrapError(f"cannot read interrupted bootstrap journal {journal}: {exc}") from exc
    if not isinstance(transaction, dict):
        raise BootstrapError(f"invalid interrupted bootstrap journal {journal}; leave it in place for inspection")
    valid_states = {"publishing", "committed"}
    state = transaction.get("state")
    outputs = transaction.get("outputs")
    if not isinstance(state, str) or state not in valid_states or not isinstance(outputs, list) \
            or len(outputs) != len(PUBLISH_PATHS):
        raise BootstrapError(f"invalid interrupted bootstrap journal {journal}; leave it in place for inspection")
    valid_statuses = {"pending", "publishing", "published"}
    for i, (entry, rel) in enumerate(zip(outputs, PUBLISH_PATHS)):
        status = entry.get("status") if isinstance(entry, dict) else None
        if (not isinstance(entry, dict) or entry.get("path") != rel or entry.get("backup") != str(i)
                or type(entry.get("had_old")) is not bool or not isinstance(status, str)
                or status not in valid_statuses):
            raise BootstrapError(f"invalid interrupted bootstrap journal {journal}; leave it in place for inspection")
    return transaction


def _publish_output(target, staging, backup, entry):
    destination = target / entry["path"]
    staged = staging / entry["path"]
    saved = backup / entry["backup"]
    if _exists(destination):
        saved.parent.mkdir(parents=True, exist_ok=True)
        os.replace(destination, saved)
    if _exists(staged):
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, destination)


def _rollback_transaction(target, transaction_dir):
    journal = transaction_dir / "transaction.json"
    transaction = _load_transaction(journal)
    errors = []
    for entry in reversed(transaction["outputs"]):
        destination = target / entry["path"]
        saved = transaction_dir / "backup" / entry["backup"]
        try:
            if _exists(saved):
                _remove(destination)
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(saved, destination)
            elif not entry["had_old"] and entry["status"] != "pending":
                _remove(destination)
        except OSError as exc:
            errors.append(f"{entry['path']}: {exc}")
    if errors:
        raise BootstrapError("could not restore the previous install; transaction journal remains at "
                             f"{journal}:\n  " + "\n  ".join(errors))
    shutil.rmtree(transaction_dir)


def recover_interrupted_install(target):
    """Roll back an incomplete publication or discard an unpublished staging directory."""
    target = pathlib.Path(target)
    for transaction_dir in sorted(target.glob(f"{TRANSACTION_PREFIX}*")):
        marker = transaction_dir / TRANSACTION_MARKER
        if transaction_dir.is_symlink() or not transaction_dir.is_dir():
            raise BootstrapError(f"unrecognized bootstrap transaction path {transaction_dir}; inspect it before "
                                 "removing it")
        try:
            is_ours = not marker.is_symlink() and marker.read_text(encoding="utf-8") == TRANSACTION_MARKER_CONTENT
        except (OSError, UnicodeDecodeError):
            is_ours = False
        if not is_ours:
            continue
        journal = transaction_dir / "transaction.json"
        if not journal.exists():
            shutil.rmtree(transaction_dir)
            continue
        transaction = _load_transaction(journal)
        if transaction.get("state") == "committed":
            try:
                shutil.rmtree(transaction_dir)
            except OSError as exc:
                raise BootstrapError(f"could not clean committed bootstrap transaction {transaction_dir}: {exc}") from exc
        else:
            _rollback_transaction(target, transaction_dir)


def publish_install(target, transaction_dir):
    """Publish staged paths individually; the journal permits rollback, not multi-path atomicity."""
    target = pathlib.Path(target)
    transaction_dir = pathlib.Path(transaction_dir)
    staging = transaction_dir / "stage"
    backup = transaction_dir / "backup"
    outputs = [{"path": rel, "backup": str(i), "had_old": _exists(target / rel), "status": "pending"}
               for i, rel in enumerate(PUBLISH_PATHS)]
    transaction = {"state": "publishing", "outputs": outputs}
    journal = transaction_dir / "transaction.json"
    _save_transaction(journal, transaction)
    try:
        for entry in outputs:
            entry["status"] = "publishing"
            _save_transaction(journal, transaction)
            _publish_output(target, staging, backup, entry)
            entry["status"] = "published"
            _save_transaction(journal, transaction)
        transaction["state"] = "committed"
        _save_transaction(journal, transaction)
    except BaseException as exc:
        try:
            _rollback_transaction(target, transaction_dir)
        except Exception as rollback_exc:
            raise BootstrapError(f"publication failed ({exc}); recovery is required: {rollback_exc}") from exc
        if isinstance(exc, Exception):
            raise BootstrapError(f"publication failed; previous install was restored: {exc}") from exc
        raise
    try:
        shutil.rmtree(transaction_dir)
    except OSError as exc:
        raise BootstrapError(f"install was published, but transaction cleanup failed at {transaction_dir}: {exc}; "
                             "the next bootstrap run will retry cleanup") from exc


def _copy_existing(source, destination):
    if source.is_dir():
        root = source.resolve() if source.is_symlink() else source
        shutil.copytree(root, destination, symlinks=True, dirs_exist_ok=True)
    elif source.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _seed_staging(target, staging):
    for rel in (".migration/adoption.yaml", LINKS_DIR, ".github/agents", ".github/workflows", ".github/hooks",
                ".migration/ledger",
                ".migration/returns", ".migration/evidence/runs",
                ".migration/harness/legacy-returns.json", ".github/copilot-instructions.md", ".gitignore"):
        _copy_existing(target / rel, staging / rel)


def frontmatter_name(skill_md):
    m = re.match(r"^---\n(.*?)\n---", skill_md.read_text(encoding="utf-8"), re.S)
    if not m:
        return None
    n = re.search(r"^name:\s*['\"]?([^'\"\n]+?)['\"]?\s*$", m.group(1), re.M)
    return n.group(1) if n else None


def harness_identity():
    version = yaml.safe_load((ROOT / "templates/migration/profile.yaml").read_text())["harness_version"]
    try:
        commit = run(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).strip()
        dirty = bool(run(["git", "-C", str(ROOT), "status", "--porcelain"]).strip())
    except (subprocess.CalledProcessError, FileNotFoundError):
        commit, dirty = "0" * 40, True
    return version, commit, dirty


def upsert_block(text, key, block):
    """Insert or replace one marked block; content outside the markers is preserved."""
    start, end = BLOCKS[key]
    block = block.strip("\n") + "\n"
    m = re.search(re.escape(start) + r".*?" + re.escape(end) + r"\n?", text, re.S)
    if m:
        return text[:m.start()] + block + text[m.end():]
    if key == "afs":  # harness block goes first (ADR-0015)
        return block + ("\n" + text if text.strip() else "")
    return (text.rstrip("\n") + "\n\n" if text.strip() else "") + block


# ---------- steps ----------

def load_inputs(profile_path, caps_path):
    errors = []
    schemas = ROOT / "schemas"
    profile = validate.check(validate.load_schema(schemas, "profile.schema.json"), profile_path, errors)
    caps = validate.check(validate.load_schema(schemas, "capabilities.schema.json"), caps_path, errors)
    if errors:
        raise BootstrapError("invalid inputs:\n  " + "\n  ".join(errors))
    return profile, caps


def plan_skills(lock, packs, offline, skip_private=False):
    """Every skill to install: (name, origin, source dict|None, path)."""
    plan, seen = [], {}
    for origin, l in [("menu", lock)] + [(f"stack:{p['stack']}", p) for p in packs]:
        for s in l["skills"]:
            if s["name"] in seen:
                raise BootstrapError(f"skill {s['name']} is in both {seen[s['name']]} and {origin}")
            seen[s["name"]] = origin
            if s["install"] == "upstream" and offline:
                continue
            if skip_private and s["install"] == "upstream" and l["sources"][s["source"]].get("private"):
                continue
            src = l["sources"][s["source"]] if s["install"] == "upstream" else None
            plan.append({"name": s["name"], "origin": origin, "install": s["install"], "source": src,
                         "source_key": s.get("source"), "path": s["path"], "roles": s.get("roles", []),
                         "status": s.get("status"), "license": s.get("license")})
    return plan


def link_target(name):
    return f"../../{SKILLS_DIR}/{name}"


def link_skills(target, plan):
    """`.claude/skills/<name>` -> `../../.agents/skills/<name>` for every harness skill (ADR-0114). A link the
    harness made for a skill it no longer installs is removed; anything else there is the repo's own and kept."""
    links = target / LINKS_DIR
    links.mkdir(parents=True, exist_ok=True)
    names = {s["name"] for s in plan}
    for p in links.iterdir():
        if p.is_symlink() and os.readlink(p).replace("\\", "/").startswith(f"../../{SKILLS_DIR}/") \
                and p.name not in names:
            p.unlink()
    for name in sorted(names):
        p = links / name
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            raise BootstrapError(f"{LINKS_DIR}/{name} is a folder of the repo's own; the harness skill {name} "
                                 f"needs that name for its link (ADR-0114): rename the folder")
        os.symlink(link_target(name), p, target_is_directory=True)


def install_skills(target, plan, cache, notes):
    dest_root = target / SKILLS_DIR
    if dest_root.exists():  # harness-owned folder: a re-run replaces it whole
        shutil.rmtree(dest_root)
    for s in plan:
        dest = dest_root / s["name"]
        if s["install"] == "harness":
            shutil.copytree(ROOT / s["path"], dest)
            continue
        if s["install"] == "vendored":  # committed afs- copy with its own PROVENANCE.md and LICENSE
            shutil.copytree(ROOT / "skills" / s["name"], dest)
            continue
        src = s["source"]
        repo_dir = fetch(src["repo"], src["commit"], cache)
        shutil.copytree(repo_dir / s["path"], dest, ignore=shutil.ignore_patterns(".git"))
        fm = frontmatter_name(dest / "SKILL.md")
        if fm != s["name"]:
            notes.append(f"skill {s['name']}: upstream frontmatter name is {fm!r}")
        license_note = s.get("license") or src["license"]
        if not (dest / "LICENSE").exists() and (repo_dir / "LICENSE").exists():
            shutil.copyfile(repo_dir / "LICENSE", dest / "LICENSE")
        if s.get("status") == "needs-license":
            license_note = "none declared upstream yet (the author's own skill; license pending)"
            notes.append(f"skill {s['name']}: needs a license before it ships publicly")
        write(dest / "PROVENANCE.md",
              f"# Provenance: {s['name']}\n\n"
              f"- Upstream: [{src['repo']}](https://github.com/{src['repo']}/tree/{src['commit']}/{s['path']})\n"
              f"- Commit: `{src['commit']}`\n"
              f"- License: {license_note}\n"
              f"- Installed by AI Factory Swarm bootstrap ({s['origin']}); unchanged except this file"
              f"{' and the upstream LICENSE' if (dest / 'LICENSE').exists() and not (repo_dir / s['path'] / 'LICENSE').exists() else ''}.\n")


ADOPTION = ".migration/adoption.yaml"


def adopt_baseline(target, profile, harness_commit):
    """ADR-0112: record the baseline of a migration the harness did not start, before installing, so installed.json
    lists it (immutable from then on). Refuses when a baseline exists or the target has uncommitted changes."""
    import adoption
    if (target / ADOPTION).exists():
        raise BootstrapError(f"{ADOPTION} already exists: the adoption baseline is written once (ADR-0112)")
    dirty = [ln[3:] for ln in run(["git", "-C", str(target), "status", "--porcelain"]).splitlines()
             if ln[3:] and not ln[3:].startswith(adoption.NOT_TARGET + (".gitignore", ".afs-bootstrap"))]
    if dirty:
        raise BootstrapError("--adopt needs the target's code committed, so the baseline is a commit; uncommitted: "
                             + ", ".join(dirty[:10]))
    names = (((profile.get("graph") or {}).get("enrich") or {}).get("target")) or []
    packs = [ROOT / "tools/rules" / f"{n}.yaml" for n in names if (ROOT / "tools/rules" / f"{n}.yaml").is_file()]
    doc = adoption.inventory(target, "HEAD", packs, harness_commit)
    write(target / ADOPTION,
          "# The adoption baseline (ADR-0112), written once at setup; never edit it.\n"
          "# What is still unverified is derived from it (afs-adopt status), not written back.\n"
          + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    return (f"adopted at {doc['adopted_at'][:12]}: {len(doc['entry_points'])} entry point(s) from {len(packs)} rule "
            f"pack(s), {len(doc['files'])} file(s), {len(doc['tests'])} test file(s) in {ADOPTION} (ADR-0112)")


LEGACY_RETURNS = ".migration/harness/legacy-returns.json"


def legacy_returns(target):
    """Return files committed before ADR-0017 (journal missing or without a Result column).

    Written once, at the first install that knows the rule, and kept as-is by later installs, so a return
    added afterwards can never become exempt. check_installed keeps it unchanged."""
    existing = target / LEGACY_RETURNS
    if existing.exists():
        return existing.read_text(encoding="utf-8")
    names = []
    for ret in sorted((target / ".migration/returns").glob("*.y*ml")):
        journal = target / ".migration/evidence/runs" / f"{ret.name.split('.')[0]}.md"
        if not journal.exists() or "| Result |" not in journal.read_text(encoding="utf-8"):
            names.append(ret.name)
    return json.dumps({"rule": "ADR-0017", "returns": names}, indent=2) + "\n"


def install_harness(target, lock):
    h = target / ".migration/harness"
    legacy = legacy_returns(target)
    if h.exists():
        shutil.rmtree(h)
    write(target / LEGACY_RETURNS, legacy)
    for t in HARNESS_TOOLS:
        dst = h / "tools" / t
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "tools" / t, dst)
        dst.chmod(0o755)
    shutil.copytree(ROOT / "schemas", h / "schemas")
    shutil.copytree(ROOT / "stacks", h / "stacks")          # stack_packs.py / stack_gaps.py read them (ADR-0100)
    for plugin in lock.get("plugins", []):
        for p in plugin.get("patches", []):
            dst = h / "patches" / p
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "patches" / p, dst)


def install_agents(target):
    d = target / ".github/agents"
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("afs-*.agent.md"):
        old.unlink()
    for a in sorted((ROOT / "agents").glob("afs-*.agent.md")):
        shutil.copyfile(a, d / a.name)


def write_state(target, profile, profile_path, caps_doc):
    m = target / ".migration"
    write(m / "source.lock",
          f"# Pinned, read-only migration source. Written by bootstrap; change only through a new setup PR.\n"
          f"repo: {profile['source']['repo']}\nsha: {profile['source']['sha']}\npath: {profile['source'].get('path', '')}\n")
    if not (m / "profile.yaml").exists() or not (m / "profile.yaml").samefile(profile_path):
        shutil.copyfile(profile_path, m / "profile.yaml")
    write(m / "capabilities.yaml",
          "# Capability checklist (ADR-0012), written by bootstrap. A gap blocks Phase 2 until its ticket is resolved.\n"
          + yaml.safe_dump(caps_doc, sort_keys=False, allow_unicode=True, width=110))
    (m / "ledger").mkdir(exist_ok=True)
    if not any((m / "ledger").iterdir()):
        write(m / "ledger/.gitkeep", "")


def build_outputs(packs):
    """Paths a stack pack's legacy build writes inside the source tree (ADR-0057), in pack order."""
    out = []
    for pack in packs or []:
        for p in pack.get("source_build_outputs") or []:
            if p not in out:
                out.append(p)
    return out


SESSION_PINS = ".migration/harness/session-setup.json"


def project_marker(packs):
    """The path glob that shows a target has code, so its gates start (ADR-0100): the most specific selected pack's
    (a framework's before a language's); manage.py when no pack names one."""
    for p in sorted(packs or [], key=lambda p: 0 if p.get("layer") == "framework" else 1):
        if p.get("project_marker") and "target" in (p.get("_sides") or ["target"]):
            return p["project_marker"]
    return "manage.py"


def session_pins(lock, profile=None, packs=None):
    """What afs-session-setup installs (ADR-0085), from the same lock and profile copilot-setup-steps is filled
    from, so a local worker session gets the cloud session's RTK, Python and Understand Anything."""
    rtk, ua = lock["tools"][0], lock["sources"]["understand-anything"]
    return json.dumps({
        "rtk": {"repo": rtk["repo"], "version": rtk["version"], "asset": rtk["asset"],
                "assets": rtk.get("assets") or {"x86_64": rtk["asset"]}},
        "python": check_runtime.python_version(profile or {}, DEFAULT_PYTHON),
        "pip_packages": PIP_PACKAGES.split(),
        "copilot_sdk": COPILOT_SDK_VERSION,
        "understand_anything": {"repo": ua["repo"], "commit": ua["commit"],
                                "patches": [p for pl in lock.get("plugins", []) for p in pl.get("patches", [])]},
        "source_build_outputs": build_outputs(packs),
        "in_repo_source": bool(in_repo_source_path(profile or {})),
        "dotnet_tools": [tool for p in packs or [] for tool in p.get("dotnet_tools") or []],
        "host_tools": [tool for p in packs or [] for tool in p.get("host_tools") or []],
    }, indent=2) + "\n"


def write_copilot_files(target, lock, version, commit, profile=None, packs=None):
    rtk = lock["tools"][0]
    ua_src = lock["sources"]["understand-anything"]
    patches = [p for pl in lock.get("plugins", []) for p in pl.get("patches", [])]
    ua_patch_steps = "\n".join(
        f'          git -C "$ua" apply "$GITHUB_WORKSPACE/.migration/harness/patches/{p}"' for p in patches)
    fmt = dict(harness_version=version, harness_commit_short=commit[:7], rtk_version=rtk["version"],
               rtk_repo=rtk["repo"], rtk_asset=rtk["asset"], python_version=check_runtime.python_version(profile or {}, DEFAULT_PYTHON),
               pip_packages=PIP_PACKAGES, ua_repo=ua_src["repo"], ua_commit=ua_src["commit"],
               ua_commit_short=ua_src["commit"][:7], ua_patch_steps=ua_patch_steps,
               source_build_outputs=" ".join(build_outputs(packs)),
               project_marker=project_marker(packs), copilot_cli_version=COPILOT_CLI_VERSION,
               copilot_sdk_version=COPILOT_SDK_VERSION)
    write(target / SESSION_PINS, session_pins(lock, profile, packs))
    tpl = ROOT / "templates/target"
    for name in ("copilot-setup-steps.yml", "afs-harness-check.yml", "afs-understand.yml", "afs-acceptance.yml", "afs-costs.yml",
                 "afs-map-fog.yml", "afs-ticket-guard.yml", "afs-signoff.yml", "afs-snapshot.yml", "afs-stack-refresh.yml",
                 "afs-flaky.yml", "afs-refactor.yml", "afs-self-hosted.yml", "afs-spec-mutation.yml"):
        write(target / ".github/workflows" / name, (tpl / name).read_text(encoding="utf-8").format(**fmt))
    rec = stack_packs.recorder(packs, profile)
    if rec:   # ADR-0104: the legacy app is recorded on the runner its source pack names
        write(target / ".migration/harness/recorder.json", json.dumps(rec, indent=2) + "\n")
        write(target / ".github/workflows/afs-record.yml", (tpl / "afs-record.yml").read_text(encoding="utf-8").format(
            **fmt, recorder_runner=rec.get("runner") or "ubuntu-latest"))
    srv = stack_packs.serve(packs, profile)
    if srv:   # ADR-0105: how afs-spec's HTTP adapter starts the target
        write(target / ".migration/harness/serve.json", json.dumps(srv, indent=2) + "\n")
    (target / ".github/hooks").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "templates/rtk/rtk-rewrite.json", target / ".github/hooks/rtk-rewrite.json")
    shutil.copyfile(ROOT / "templates/hooks/afs-cost.json", target / ".github/hooks/afs-cost.json")   # ADR-0021
    shutil.copyfile(ROOT / "templates/hooks/afs-finish.json", target / ".github/hooks/afs-finish.json")   # ADR-0034
    ci = target / ".github/copilot-instructions.md"
    text = ci.read_text(encoding="utf-8") if ci.exists() else ""
    text = upsert_block(text, "afs", (tpl / "afs-instructions.md").read_text(encoding="utf-8"))
    text = upsert_block(text, "rtk", (ROOT / "templates/rtk/copilot-instructions-block.md").read_text(encoding="utf-8"))
    write(ci, text)


def in_repo_source_path(profile):
    """The source's path when the source lives in the target repository itself, else "" (ADR-0057)."""
    src, tgt = profile.get("source") or {}, profile.get("target") or {}
    if not src.get("repo") or src.get("repo") != tgt.get("repo"):
        return ""
    return str(src.get("path") or "")


def merge_gitignore(target, packs=None, src=None):
    gi = target / ".gitignore"
    lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    # ADR-0057: a source kept inside the target repo (path in source.lock) is built in place; its output
    # is never the migration's work (synthetic SY-01 committed 50 files of legacy/target/).
    src = (src or "").strip().strip("/")
    built = [f"/{src}/{p}" for p in build_outputs(packs)] if src and src != "." else []
    for entry in (".source/", "/.source", ".migration/runs/", ".migration/data/snapshot/", ".migration/data/target-export/",   # ADR-0032: data never committed
                  "__pycache__/", "*.afs-spec-mutation", *built):   # synthetic SY-01: a session committed the harness tools' bytecode
        if entry not in lines:
            lines.append(entry)
    write(gi, "\n".join(lines) + "\n")


def write_manifest(target, version, commit, plan):
    entries = [{"path": f".github/agents/{a.name}", "kind": "agent"} for a in sorted((target / ".github/agents").glob("afs-*.agent.md"))]
    entries += [{"path": f"{SKILLS_DIR}/{s['name']}", "kind": "skill", "origin": s["origin"],
                 "install": s["install"],
                 **({"repo": s["source"]["repo"], "commit": s["source"]["commit"], "upstream_path": s["path"]}
                    if s["source"] else {})} for s in plan]
    entries += [{"path": ".github/hooks/rtk-rewrite.json", "kind": "hook"},
                {"path": ".github/hooks/afs-cost.json", "kind": "hook"},
                {"path": ".github/hooks/afs-finish.json", "kind": "hook"},
                {"path": ".migration/harness/tools", "kind": "tools"},
                {"path": SESSION_PINS, "kind": "pins"},
                {"path": ".migration/harness/schemas", "kind": "schemas"},
                {"path": LEGACY_RETURNS, "kind": "legacy"}]
    if (target / ADOPTION).exists():           # the adoption baseline: immutable once recorded (ADR-0112)
        entries.append({"path": ADOPTION, "kind": "adoption"})
    if (target / ".migration/harness/patches").exists():
        entries.append({"path": ".migration/harness/patches", "kind": "patches"})
    for e in entries:
        e["files"] = files_of(target, e["path"])
    entries += [{"path": f"{LINKS_DIR}/{s['name']}", "kind": "skill-link", "link": link_target(s["name"]),
                 "files": {}} for s in plan]
    write(target / ".migration/harness/installed.json", json.dumps(
        {"harness_version": version, "harness_commit": commit,
         "installed_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "entries": entries}, indent=2) + "\n")


def gh(*args):
    return run([os.environ.get("AFS_GH", "gh"), *args])


def open_gap_issues(caps_doc, target_repo):
    created = []
    for c in caps_doc["capabilities"]:
        if c["status"] != "gap" or c.get("ticket") != "new":
            continue
        body = (f"Bootstrap found a **capability gap**: `{c['id']}` ({c['applies_to']}).\n\n"
                f"{c.get('notes', '').strip()}\n\n"
                "**Blocks Phase 2** until resolved (ADR-0012). Resolve it by one of:\n"
                "- pinning a skill or tool that provides it (harness PR to the skill lock or a stack pack), or\n"
                "- writing a skill for it (e.g. with `skill-creator`), or\n"
                "- recording an approved waiver in `.migration/capabilities.yaml`.\n\n"
                "Then set its status in `.migration/capabilities.yaml` and close this issue.\n")
        url = gh("api", f"repos/{target_repo}/issues", "--method", "POST",
                 "-f", f"title=Capability gap: {c['id']} ({c['applies_to']})", "-f", f"body={body}",
                 "-f", "labels[]=afs:capability-gap", "--jq", ".html_url").strip().splitlines()[-1]
        m = re.search(r"github\.com/([^/]+/[^/]+)/issues/(\d+)", url)
        if not m:
            raise BootstrapError(f"could not parse issue URL from gh output: {url!r}")
        c["ticket"] = f"{m.group(1)}#{m.group(2)}"
        created.append(c["ticket"])
    return created


def ensure_labels(target_repo):
    """Create or update the tracker labels (REST only: the GraphQL API may be unavailable)."""
    existing = set(gh("api", f"repos/{target_repo}/labels", "--paginate", "--jq", ".[].name").split("\n"))
    for name, color, desc in LABELS:
        if name in existing:
            gh("api", f"repos/{target_repo}/labels/{name}", "--method", "PATCH",
               "-f", f"color={color}", "-f", f"description={desc}")
        else:
            gh("api", f"repos/{target_repo}/labels", "--method", "POST",
               "-f", f"name={name}", "-f", f"color={color}", "-f", f"description={desc}")


def checked_at(target, caps_doc):
    """The checklist's check time: kept when the checklist is unchanged, so a re-install (a harness rollout)
    doesn't rewrite a line every open PR touching capabilities.yaml then conflicts on (synthetic SY-02, SY-03)."""
    try:
        previous = yaml.safe_load((pathlib.Path(target) / ".migration/capabilities.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        previous = None
    strip = lambda d: {k: v for k, v in (d or {}).items() if k != "checked_at"}
    if isinstance(previous, dict) and previous.get("checked_at") and strip(previous) == strip(caps_doc):
        return previous["checked_at"]
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_profile_services(profile, target):
    """The profile's test services must name a compose file the target has: every CI job and Copilot setup
    step starts them, so a missing file fails the setup PR's every check (synthetic target, SY-01)."""
    services = (profile or {}).get("services")
    if not services:
        return
    compose = pathlib.Path(target) / services.get("compose", "")
    if not compose.is_file():
        raise BootstrapError(f"profile services.compose names {services.get('compose')!r}, which the target "
                             f"doesn't have. Write the test services first (`afs-bootstrap` step 4, with "
                             f"docker-compose-orchestration); CI and Copilot setup steps start them")


def check_release(allow_unreleased):
    """Install only what is on the harness's main branch, committed: an installed.json naming a branch commit
    or a dirty tree can't be reproduced, and an unmerged change reaches a target unreviewed."""
    if allow_unreleased:
        return
    _, commit, dirty = harness_identity()
    if dirty:
        raise BootstrapError("the harness checkout has uncommitted changes; commit them (or check out main) "
                             "before installing, or pass --allow-unreleased for a throwaway target")
    try:
        run(["git", "-C", str(ROOT), "fetch", "--quiet", "origin", "main"])
        on_main = subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", commit, "FETCH_HEAD"],
                                 capture_output=True).returncode == 0
    except (subprocess.CalledProcessError, FileNotFoundError):
        on_main = False
    if not on_main:
        raise BootstrapError(f"harness commit {commit[:7]} isn't on origin/main; check out main (an unmerged "
                             f"branch must not reach a target), or pass --allow-unreleased for a throwaway target")


import stack_packs  # noqa: E402
from stack_packs import LAYERS, declared_stacks, pack_graph, profile_skill_names, select_packs  # noqa: E402,F401  (ADR-0100)


def check_stack_gaps(unmatched, caps_doc):
    """ADR-0100: a declared stack no selected pack matches or covers is a capability gap. The checklist must name
    it in a `stack-pack` entry (gap with its ticket, waived, or not applicable), so the gap stops the migration
    as any other does (ADR-0012), and the onboarding flow drafts its pack (ADR-0101)."""
    named = {}
    for c in caps_doc.get("capabilities") or []:
        if c.get("id") == "stack-pack":
            for st in c.get("stacks") or []:
                named[(c.get("applies_to"), str(st).strip().lower())] = c.get("status")
    missing = [f"{side}: {st}" for side, sts in unmatched.items() for st in sts
               if (side, st) not in named and ("both", st) not in named]
    if missing:
        raise BootstrapError(
            "no stack pack matches or covers these declared stacks (ADR-0100):\n  " + "\n  ".join(missing) + "\n"
            "Add a `stack-pack` capability to the checklist for each side, listing them under `stacks:`: "
            "`status: gap` with `ticket: new` (bootstrap opens the issue; the onboarding flow drafts the pack, "
            "ADR-0101), `waived` with the operator's reason, or `not-applicable` for a stack that needs nothing")


def check_profile_graph(profile, packs):
    """ADR-0020: a stack pack's graph enrichers and required types must be in the profile, explicitly."""
    graph = profile.get("graph") or {}
    for pack in packs:
        want = pack_graph(pack)
        for side, enrichers in (want.get("enrich") or {}).items():
            have = set((graph.get("enrich") or {}).get(side) or [])
            if not set(enrichers) <= have:
                raise BootstrapError(f"profile graph.enrich.{side} must include {enrichers} (stack pack "
                                     f"{pack.get('stack')}, ADR-0020); without them the {side} graph has no "
                                     "tables, routes or data links")
        for side, types in (want.get("require") or {}).items():
            have = (graph.get("require") or {}).get(side) or {}
            for kind in ("nodes", "edges"):
                lacking = sorted(set(types.get(kind) or []) - set(have.get(kind) or []))
                if lacking:
                    raise BootstrapError(f"profile graph.require.{side}.{kind} must include {lacking} (stack pack "
                                         f"{pack.get('stack')}, ADR-0020)")


def scaffold_shared_test_setup(target, profile, packs):
    """Create each `target.shared_test_files` file that doesn't exist yet, from the stack pack's
    `shared_test_setup`. An existing file is never touched: the project owns it once it exists.

    The migrator rule asks for project-wide test isolation, but in the eval (base-r1, b2-r1) agents kept
    hitting the shared-state failure and stopping without creating the fixture. Present from the start, it
    can't be forgotten."""
    templates = {}
    for pack in packs:
        for rel, text in (pack.get("shared_test_setup") or {}).items():
            if rel in templates and templates[rel] != text:
                raise BootstrapError(f"stack packs disagree on shared test file {rel} (ADR-0100): pick one")
            templates[rel] = text
    notes = []
    for rel in (profile.get("target") or {}).get("shared_test_files") or []:
        path = pathlib.Path(target) / rel
        if path.exists() or rel not in templates:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(templates[rel], encoding="utf-8")
        notes.append(f"created {rel} (project-wide test isolation from the stack pack; commit it)")
    return notes


def check_profile_skills(profile, installed, offline):
    refs = []

    def walk(node, where):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{where}.{k}")
        elif isinstance(node, list):
            refs.extend((where, n) for n in node)
    walk(profile.get("skills", {}), "skills")
    missing = [f"{w}: {n}" for w, n in refs if n not in installed]
    if missing and not offline:
        raise BootstrapError("profile references skills that are not installed:\n  " + "\n  ".join(missing))
    return missing


# ---------- main ----------

def bootstrap(target, profile_path, caps_path, pack_paths=(), create_gap_issues=False, offline=False,
              skip_private=False, adopt=False):
    target = pathlib.Path(target)
    if not target.is_dir():
        raise BootstrapError(f"target {target} is not a directory")
    with bootstrap_lock(target):
        recover_interrupted_install(target)
        return _bootstrap_locked(target, profile_path, caps_path, pack_paths, create_gap_issues, offline,
                                 skip_private, adopt)


def _bootstrap_locked(target, profile_path, caps_path, pack_paths, create_gap_issues, offline, skip_private,
                      adopt=False):
    profile, caps = load_inputs(profile_path, caps_path)
    check_profile_services(profile, target)
    caps_doc = yaml.safe_load(pathlib.Path(caps_path).read_text(encoding="utf-8"))
    new_gaps = [c["id"] for c in caps_doc["capabilities"] if c["status"] == "gap" and c.get("ticket") == "new"]
    if new_gaps and not create_gap_issues:
        raise BootstrapError(f"gap(s) {', '.join(new_gaps)} have ticket 'new'; rerun with --create-gap-issues "
                             "or give an existing ticket")
    lock = json.loads((ROOT / "skills.lock.json").read_text(encoding="utf-8"))
    packs, unmatched = select_packs(profile, forced=pack_paths)
    plan = plan_skills(lock, packs, offline, skip_private)
    check_profile_graph(profile, packs)
    missing = check_profile_skills(profile, {s["name"] for s in plan}, offline)
    version, commit, dirty = harness_identity()
    notes = [f"harness has uncommitted changes; installed.json records {commit[:7]}"] if dirty else []
    if missing:
        notes.append(f"offline: {len(missing)} profile skill reference(s) not installed")
    notes.append("stack packs: " + (", ".join(f"{p['stack']} ({p['layer'] if 'layer' in p else 'given'}"
                                          + (f", {'+'.join(p['_sides'])}" if p.get("_sides") else ", skills only")
                                          + ")" for p in packs) or "none"))
    check_stack_gaps(unmatched, caps_doc)
    if adopt:
        notes.append(adopt_baseline(target, profile, commit))

    transaction_dir = pathlib.Path(tempfile.mkdtemp(prefix=TRANSACTION_PREFIX, dir=target))
    staging = transaction_dir / "stage"
    cache = {}
    try:
        (transaction_dir / TRANSACTION_MARKER).write_text(TRANSACTION_MARKER_CONTENT, encoding="utf-8")
        staging.mkdir()
        _seed_staging(target, staging)
    except BaseException:
        shutil.rmtree(transaction_dir, ignore_errors=True)
        raise
    try:
        install_skills(staging, plan, cache, notes)
        link_skills(staging, plan)
        install_harness(staging, lock)
        install_agents(staging)
        write_copilot_files(staging, lock, version, commit, profile, packs)
        merge_gitignore(staging, packs, in_repo_source_path(profile))
        write_manifest(staging, version, commit, plan)

        created = []
        if create_gap_issues:
            ensure_labels(profile["target"]["repo"])
            created = open_gap_issues(caps_doc, profile["target"]["repo"])
        caps_doc["checked_at"] = checked_at(target, caps_doc)
        write_state(staging, profile, profile_path, caps_doc)

        errors = []
        validate.check(validate.load_schema(ROOT / "schemas", "capabilities.schema.json"),
                       staging / ".migration/capabilities.yaml", errors)
        if errors:
            raise BootstrapError("staged capabilities.yaml is invalid:\n  " + "\n  ".join(errors))
        _, problems = check_installed.check(staging)
        if problems:
            raise BootstrapError("staged install failed its drift check:\n  " + "\n  ".join(problems))

        publish_install(target, transaction_dir)
    except BaseException:
        if transaction_dir.exists() and not (transaction_dir / "transaction.json").exists():
            shutil.rmtree(transaction_dir, ignore_errors=True)
        raise
    finally:
        # fetch() checks each upstream out into its own temp folder; remove them (one run left 13, ~260 MB).
        for d in cache.values():
            if isinstance(d, pathlib.Path) and d.name.startswith("afs-src-"):
                shutil.rmtree(d, ignore_errors=True)
    notes += scaffold_shared_test_setup(target, profile, packs)
    gaps = [f"{c['id']} → {c.get('ticket')}" for c in caps_doc["capabilities"] if c["status"] == "gap"]
    return {"skills": len(plan), "agents": len(list((target / ".github/agents").glob("afs-*.agent.md"))),
            "gaps": gaps, "issues_created": created, "notes": notes, "harness": f"{version} ({commit[:7]})"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--capabilities", required=True)
    ap.add_argument("--stack-pack", action="append", default=[])
    ap.add_argument("--create-gap-issues", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--skip-private-sources", action="store_true",
                    help="leave out skills from sources the lock marks private (CI without access)")
    ap.add_argument("--adopt", action="store_true",
                    help="adopt a migration the harness did not start: record its baseline (ADR-0112, afs-adopt)")
    ap.add_argument("--allow-unreleased", action="store_true",
                    help="install from a harness commit that isn't on origin/main, or a dirty tree (tests, CI)")
    a = ap.parse_args()
    try:
        check_release(a.allow_unreleased)
        r = bootstrap(a.target, a.profile, a.capabilities, a.stack_pack, a.create_gap_issues, a.offline,
                      a.skip_private_sources, adopt=a.adopt)
    except BootstrapError as e:
        print(f"bootstrap: {e}", file=sys.stderr)
        return 2 if isinstance(e, BootstrapLockError) else 1
    print(f"harness {r['harness']}: {r['agents']} agents, {r['skills']} skills installed")
    for g in r["gaps"]:
        print(f"gap: {g}")
    for n in r["notes"]:
        print(f"note: {n}")
    print("operator: repository settings bootstrap cannot make are listed in "
          "https://github.com/martins-vds/ai-factory-swarm/blob/main/docs/operator-setup.md:")
    for line in OPERATOR_CHECKLIST:
        print(f"  [ ] {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
