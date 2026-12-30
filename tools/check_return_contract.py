#!/usr/bin/env python3
"""Fail an agent PR that does not commit its return file (harness rule, migration contract).

Usage (in CI, on pull_request events, with full history):
  python .migration/harness/tools/check_return_contract.py --base origin/<base branch>
                                                           [--event $GITHUB_EVENT_PATH]

Applies to agent PRs only: head branch `copilot/…` (a cloud session) or `local/…` (a local worker's session,
ADR-0080), or a bot/Copilot author. Others pass untouched, and so do the harness workflows' own PRs (`afs/graph-…`,
`afs/recordings-…`, `afs/refactor-…`), which no agent session made.
An agent PR must add or update at least one `.migration/returns/<ticket>.<role>.yaml` (diff against
--base). When the PR body says `Fixes #N` / `Closes #N` / `Resolves #N`, one of those files must have
`issue: <owner>/<repo>#N`, or name the ticket #N is a sub-issue of (a Verifier's or a fix's own issue). The file's content is validated against schemas/return.schema.json by
`validate.py` in the same workflow. If a later run supersedes that return, a schema-valid committed
version in this PR's history may establish attribution for the same ticket/role and this exact PR.
That proves attribution only, not a passing verdict. A return contract pasted into the PR description (instead of
linked) produces a warning, not a failure, because later sessions cannot edit the description. For
finished PR-bearing returns changed against this PR's base, this event check also requires `pr:` to
identify this PR unless first-parent merge history proves the file was inherited unchanged. Superseded
attribution applies only to the same return path. Neither check proves worker completion or merge
authorization.

ADR-0082: an agent PR must also add at least one session record (`.migration/costs/<session>.json`) and one
finish-check record (`.migration/evidence/finish-check/<session>.json`, M7). The session
commits it as its last step: Copilot's final commit in the cloud, the session wrapper locally. A PR without one is
a session that didn't finish its own work.

ADR-0062: an agent PR that changes the customer spec (`.migration/spec/`) must be a Characterizer's: one of
its changed return files is `<ticket>.afs-characterizer.yaml`. Any other agent's spec change fails, stacked or
not. A human's PR is not an agent PR, so the person who owns the migration can still correct a spec.
Needs git, PyYAML and jsonschema.
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml", "jsonschema")
except ImportError:
    pass
import yaml
from jsonschema import Draft202012Validator

AGENT_AUTHORS = {"Copilot", "copilot-swe-agent[bot]", "copilot-swe-agent"}
CLOSES = re.compile(r"(?i)\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s+#(\d+)")
PR_REFERENCE = re.compile(
    r"^(?:(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(?P<ref>[1-9][0-9]*)|"
    r"https?://(?P<host>[^/\s?#]+)/(?P<url_repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/"
    r"(?P<url_ref>[1-9][0-9]*)/?)$")


# The harness's own workflows propose their output on these branches: graphs (afs-understand) and recordings
# (afs-record). No agent, ticket or session made them, so they carry no return file (M7, stand-in #30).
WORKFLOW_BRANCHES = ("afs/graph-", "afs/recordings-", "afs/refactor-")


def is_agent_pr(pr):
    author = (pr.get("user") or {}).get("login", "")
    if pr["head"]["ref"].startswith(WORKFLOW_BRANCHES):
        return False
    return (pr["head"]["ref"].startswith(("copilot/", "local/")) or author in AGENT_AUTHORS
            or author.endswith("[bot]"))


def pasted_contract(body):
    """True if the PR body pastes a return file (a yaml block with role/ticket/issue) instead of linking it."""
    for block in re.findall(r"```ya?ml\s*\n(.*?)```", body or "", re.S):
        try:
            doc = yaml.safe_load(block)
        except yaml.YAMLError:
            continue
        if isinstance(doc, dict) and "ticket" in doc and ("role" in doc or "gates" in doc):
            return True
    return False


def changed_return_files(base, root=".", head="HEAD"):
    out = subprocess.run(["git", "-C", root, "diff", "--name-only", "--diff-filter=AM", f"{base}...{head}", "--",
                          ".migration/returns/"], capture_output=True, text=True, check=True).stdout
    return [p for p in out.split() if re.search(r"\.ya?ml$", p)]


SESSION_RECORD = re.compile(r"^\.migration/costs/[A-Za-z0-9._-]+\.json$")


def added_session_records(base, root=".", head="HEAD"):
    out = subprocess.run(["git", "-C", root, "diff", "--name-only", "--diff-filter=A", f"{base}...{head}", "--",
                          ".migration/costs/"], capture_output=True, text=True, check=True).stdout
    return [p for p in out.split() if SESSION_RECORD.match(p)]


FINISH_CHECK_RECORD = re.compile(r"^\.migration/evidence/finish-check/[A-Za-z0-9._-]+\.json$")


def added_finish_checks(base, root=".", head="HEAD"):
    out = subprocess.run(["git", "-C", root, "diff", "--name-only", "--diff-filter=A", f"{base}...{head}", "--",
                          ".migration/evidence/finish-check/"], capture_output=True, text=True, check=True).stdout
    # a `manual-<ticket>-<role>.json` is a by-hand run's trace (ADR-0111), not the stop hook's: it shows nothing about
    # whether the session's hooks ran, so it doesn't satisfy this rule (WSL on stand-in #306)
    return [p for p in out.split() if FINISH_CHECK_RECORD.match(p) and not p.rsplit("/", 1)[-1].startswith("manual-")]


def added_handoffs(base, root=".", head="HEAD"):
    r = subprocess.run(["git", "-C", str(root), "diff", "--name-only", "--diff-filter=AM", f"{base}...{head}", "--",
                        ".migration/handoffs/"], capture_output=True, text=True)
    return [p for p in r.stdout.split() if p.endswith(".md")] if r.returncode == 0 else []


def session_record_problem(records, finish_checks=None):
    """ADR-0082: a session's PR adds its cost record and, since M7 (adopt#83), its finish-check record: the
    hook's proof the agent ran the PR checks before it stopped (ADR-0034). None skips the finish-check rule."""
    if not records:
        return ("no session record in this PR: the session that made it must commit .migration/costs/<session>.json "
                "as its last step (Copilot's final commit in the cloud; the afs-worker session locally). ADR-0082")
    if finish_checks is not None and not finish_checks:
        return ("no finish-check record in this PR: the session's stop hook writes "
                ".migration/evidence/finish-check/<session>.json and the session commits it with its cost record. "
                "Without it, nothing shows the agent ran the PR checks before it stopped (ADR-0034, ADR-0082). "
                "A session whose hooks didn't run (an untrusted folder, a missing .github/hooks) is the usual cause")
    return None


SPEC_DIR = ".migration/spec/"
SPEC_AUTHOR = "afs-characterizer"


def changed_spec_files(base, root=".", head="HEAD"):
    out = subprocess.run(["git", "-C", root, "diff", "--name-only", f"{base}...{head}", "--", SPEC_DIR],
                         capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def spec_owner_problem(spec_files, return_files):
    """The error for an agent PR that changes the spec without being a Characterizer's, else None."""
    if not spec_files:
        return None
    roles = {pathlib.PurePosixPath(f).name.split(".")[1] for f in return_files
             if len(pathlib.PurePosixPath(f).name.split(".")) >= 3}
    if SPEC_AUTHOR in roles:
        return None
    return ("this agent PR changes the customer spec (" + ", ".join(spec_files) + ") but isn't a Characterizer's "
            f"(its return files: {', '.join(return_files) or 'none'}). Only the Characterizer writes the spec "
            "(ADR-0062): restore those files, and raise a spec dispute as a handoff instead")


def adopted_to_migrated_problem(base, root=".", head="HEAD"):
    """ADR-0112: an adopted capability becomes `migrated` at acceptance, on acceptance evidence. M7 (adopt#25): a
    `mode: adopt` Migrator set both read capabilities `migrated` and nothing stopped it. So a ledger entry that is
    `adopted` on the base and `migrated` on the head needs a passed acceptance record on the head (added by this PR
    or already landed: `.migration/evidence/acceptance-runs/<run>-<attempt>.json`, `status: passed`) whose ticket
    lists that capability in the plan."""
    import yaml

    def show(rev, path):
        r = subprocess.run(["git", "-C", root, "show", f"{rev}:{path}"], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def diff(pattern, flt="d"):
        r = subprocess.run(["git", "-C", root, "diff", "--name-only", f"--diff-filter={flt}", f"{base}...{head}",
                            "--", pattern], capture_output=True, text=True)
        return [ln for ln in r.stdout.splitlines() if ln]

    def status(rev, path):
        text = show(rev, path)
        try:
            return (yaml.safe_load(text) or {}).get("status") if text else None
        except yaml.YAMLError:
            return None

    def cap(path):
        text = show(head, path)
        try:
            return str((yaml.safe_load(text) or {}).get("id") or pathlib.Path(path).stem)
        except yaml.YAMLError:
            return pathlib.Path(path).stem

    flipped = {cap(f): f for f in diff(".migration/ledger/*.yaml", "M")
               if status(base, f) == "adopted" and status(head, f) == "migrated"}
    if not flipped:
        return None
    # WSL on #428: the passed record excuses only the capabilities its own acceptance ticket lists in the plan.
    # Any passed record on the head counts, not only one this PR adds: on the stand-in the Auditor's PR landed the
    # record and the orchestrator's acceptance PR moved the ledger after it (#197, #198; adopt#28/#29).
    covered = set()
    listed = subprocess.run(["git", "-C", root, "ls-tree", "--name-only", f"{head}:.migration/evidence/acceptance-runs"],
                            capture_output=True, text=True).stdout.split()
    for rec in (f".migration/evidence/acceptance-runs/{n}" for n in listed if n.endswith(".json")):
        try:
            doc = json.loads(show(head, rec) or "{}")
        except ValueError:
            continue
        if doc.get("status") == "passed":
            covered |= ticket_capabilities(head, str(doc.get("ticket") or ""), show, root)
    left = sorted(c for c in flipped if c not in covered)
    if not left:
        return None
    return (f"{', '.join(flipped[c] for c in left)} went from `adopted` to `migrated` without a passed acceptance "
            f"record whose ticket's plan entry lists {'it' if len(left) == 1 else 'them'} "
            f"(`capabilities:`). An adopted capability becomes migrated at its slice's acceptance (ADR-0112, "
            f"references/adoption.md): leave it `adopted` here; the acceptance PR moves it.")


def ticket_capabilities(head, ticket, show, root="."):
    """The `capabilities` of plan ticket `ticket` at `head` (`.migration/plan/*.tickets.yaml`)."""
    import yaml
    if not ticket:
        return set()
    r = subprocess.run(["git", "-C", root, "ls-tree", "--name-only", f"{head}:.migration/plan"],
                       capture_output=True, text=True)
    for name in r.stdout.split():
        if not name.endswith(".tickets.yaml"):
            continue
        try:
            doc = yaml.safe_load(show(head, f".migration/plan/{name}") or "") or {}
        except yaml.YAMLError:
            continue
        for t in doc.get("tickets") or []:
            if isinstance(t, dict) and str(t.get("id")) == ticket:
                return {str(c) for c in t.get("capabilities") or []}
    return set()


def github_issue_title(ref):
    """The title of `owner/repo#N` via the REST API in CI; None when it can't be read."""
    import urllib.request
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    m = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", ref or "")
    if not m or not token:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{m.group(1)}/issues/{m.group(2)}",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r).get("title")
    except (OSError, ValueError):
        return None


def has_decision_map(repo):
    """True/False: the repo has an open `wayfinder:map` issue (the one the fog re-walk uses); None when it can't be read."""
    import urllib.request
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token or not repo:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues?labels=wayfinder:map&state=open&per_page=1",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return bool(json.load(r))
    except (OSError, ValueError):
        return None


def decision_map_problem(base, repo, root=".", head="HEAD", lookup=None):
    """Phase 4 (Chart) comes before the Planner: the slice plan is cut against the decision map, and each slice
    acceptance's fog re-walk graduates questions from it (ADR-0022). M7: neither the stand-in nor the adopt repo
    ever had a `wayfinder:map` issue, the Planner ran straight after the Analyst, and the re-walk found nothing to
    re-walk. So a PR that adds a Planner return needs the repo to have a decision map."""
    r = subprocess.run(["git", "-C", root, "diff", "--name-only", "--diff-filter=A", f"{base}...{head}", "--",
                        ".migration/returns/"], capture_output=True, text=True)
    if not any(n.endswith(".afs-planner.yaml") for n in r.stdout.split()):
        return None
    found = (lookup or has_decision_map)(repo)
    if found:
        return None
    if found is None:
        return ("this PR adds a Planner return, and the decision map (a `wayfinder:map` issue) couldn't be checked: "
                "run in CI with `issues: read`")
    return ("this PR adds a Planner return, but the repo has no decision map (a `wayfinder:map` issue). Chart comes "
            "first (Phase 4): the orchestrator runs `wayfinder` with the operator to chart the map, then dispatches "
            "the Planner (ADR-0022)")


def deleted_draft_problems(base, root=".", head="HEAD", title_of=None):
    """A quirk draft is an outbox the orchestrator empties with afs-quirk-open: it opens the issue, adds it to the
    `quirks` of each ledger capability the draft's *Impact* names, and deletes the file. M7 (adopt#35): a Copilot
    Characterizer deleted its own draft and answered the question itself. Every draft that existed in this branch's
    history (base..head, so one added and deleted inside the branch counts) and is gone at head needs each named
    capability to gain a `quirks:` link relative to the base, to the issue afs-quirk-open opened for it: its title is
    the draft's `# ` line. Any new link isn't enough: adopt#35's session added the ruling issues it cited."""
    title_of = title_of or github_issue_title
    import yaml
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import quirk_draft

    def git(*a):
        r = subprocess.run(["git", "-C", root, *a], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""

    def quirks(rev, cap):
        for name in git("ls-tree", "-r", "--name-only", rev, "--", ".migration/ledger/").split():
            try:
                doc = yaml.safe_load(git("show", f"{rev}:{name}")) or {}
            except yaml.YAMLError:
                continue
            if str(doc.get("id") or pathlib.Path(name).stem) == cap:
                return {str(q) for q in doc.get("quirks") or []}
        return None

    seen = {}
    for line in git("log", "--format=%H", "--name-only", "--diff-filter=AM", f"{base}..{head}", "--",
                    ".migration/quirks/").splitlines():
        if line.startswith(".migration/quirks/") and line.endswith(".md") and line not in seen:
            seen[line] = None
    problems = []
    for draft in seen:
        if subprocess.run(["git", "-C", root, "cat-file", "-e", f"{head}:{draft}"], capture_output=True).returncode == 0:
            continue                                   # still there: the quirk-drafts check covers it
        last = git("log", "-1", "--format=%H", f"{base}..{head}", "--", draft).strip()
        text = git("show", f"{last}^:{draft}") or git("show", f"{last}:{draft}")
        caps = quirk_draft.capabilities(text)
        title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), None)
        if not caps:
            problems.append(f"{draft} was deleted, but its Impact names no `Ledger capabilities:`, so nothing shows it "
                            f"was opened; restore it and run afs-quirk-open")
            continue
        gained = {c: (quirks(head, c) or set()) - (quirks(base, c) or set()) for c in caps}
        titles = {ref: title_of(ref) for refs in gained.values() for ref in refs}
        if gained and all(t is None for t in titles.values()) and titles:
            problems.append(f"{draft} was deleted; can't read the linked issues' titles to confirm afs-quirk-open "
                            f"opened it ({', '.join(sorted(titles))}): run in CI, or restore the draft")
            continue
        missing = [c for c in caps if not any(titles.get(r) == title for r in gained[c])]
        if missing:
            problems.append(f"{draft} was deleted without being opened: {', '.join(missing)} gained no `quirks:` link to an issue titled {title!r}. "
                            f"A session never answers its own quirk: restore the draft; the orchestrator runs "
                            f"afs-quirk-open and the operator rules")
    return problems


def pr_identity(value):
    """Return a normalized repository/number pair for a PR reference, without network lookup."""
    if not isinstance(value, str):
        return None
    match = PR_REFERENCE.fullmatch(value)
    if not match:
        return None
    return ((match.group("repo") or match.group("url_repo")).lower(),
            int(match.group("ref") or match.group("url_ref")),
            match.group("host").lower() if match.group("host") else None)


def identifies_same_pr(actual, expected):
    return (actual is not None and expected is not None and actual[:2] == expected[:2] and
            (actual[2] is None or actual[2] == expected[2]))


def inherited_from_merge(base, path, root=".", head="HEAD"):
    """Whether an unchanged return arrived on a merged side branch, not this PR's first-parent work."""
    def git(*args):
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None

    merges = git("rev-list", "--first-parent", "--merges", f"{base}..{head}")
    if merges is None:
        return False
    for merge in merges.splitlines():
        parents = (git("rev-list", "--parents", "-n", "1", merge) or "").split()
        if len(parents) != 3:
            continue
        _, first_parent, second_parent = parents
        merge_blob = git("rev-parse", "--verify", f"{merge}:{path}")
        first_blob = git("rev-parse", "--verify", f"{first_parent}:{path}")
        second_blob = git("rev-parse", "--verify", f"{second_parent}:{path}")
        if not merge_blob or not second_blob or merge_blob != second_blob or merge_blob == first_blob:
            continue
        later_changes = git("log", "--first-parent", "--format=%H", f"{merge}..{head}", "--", path)
        if later_changes == "":
            return True
    return False


def roles_with_pr():
    schema = pathlib.Path(__file__).resolve().parent.parent / "schemas/return.schema.json"
    doc = json.loads(schema.read_text(encoding="utf-8"))
    return {
        clause["if"]["properties"]["role"]["const"]
        for clause in doc.get("allOf", [])
        if "pr" in clause.get("then", {}).get("required", [])
    }


def github_parent(number):
    """The parent ticket of a sub-issue (a Verifier's or a fix's own issue), via the REST API in CI; else None."""
    import urllib.request
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not repo or not token:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues/{number}",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            url = json.load(r).get("parent_issue_url") or ""
    except (OSError, ValueError):
        return None
    m = re.search(r"/issues/(\d+)$", url)
    return m.group(1) if m else None


def superseded_attribution(base, current, accepted, pr_url, root, head="HEAD"):
    """Find this PR's own valid return before a later run replaced its attribution."""
    identity = re.fullmatch(r"https?://[^/]+/([^/]+/[^/]+)/pull/(\d+)", pr_url.rstrip("/"))
    if not identity:
        return None, ["the event has no canonical PR URL"]
    repo, number = identity.groups()
    pr_refs = {pr_url.rstrip("/"), f"{repo}#{number}"}
    issues = {f"{repo}#{n}" for n in accepted}
    schema = pathlib.Path(__file__).resolve().parent.parent / "schemas/return.schema.json"
    validator = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))
    rejected = []
    for path, latest in current.items():
        if not validator.is_valid(latest):
            rejected.append(f"{path}: current return is not schema-valid")
            continue
        commits = subprocess.run(
            ["git", "-C", str(root), "log", "--format=%H", "--no-merges", "--diff-filter=AM",
             f"{base}..{head}", "--", path], capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        for commit in commits:
            text = subprocess.run(
                ["git", "-C", str(root), "show", f"{commit}:{path}"],
                capture_output=True, text=True, check=True,
            ).stdout
            try:
                previous = yaml.safe_load(text)
            except yaml.YAMLError:
                rejected.append(f"{path}@{commit}: invalid YAML")
                continue
            if not isinstance(previous, dict):
                continue
            if not isinstance(previous.get("issue"), str) or not isinstance(previous.get("pr"), str):
                continue
            if previous.get("issue") not in issues or previous.get("pr") not in pr_refs:
                continue
            if any(previous.get(k) != latest.get(k) for k in ("ticket", "role")):
                rejected.append(f"{path}@{commit}: ticket/role differs from current return")
                continue
            expected_name = f"{previous.get('ticket')}.{previous.get('role')}.yaml"
            if pathlib.Path(path).name != expected_name or not validator.is_valid(previous):
                rejected.append(f"{path}@{commit}: historical return is not schema-valid or misnamed")
                continue
            return (f"{path}@{commit} (issue: {previous['issue']}, pr: {previous['pr']})"), rejected
    return None, rejected


def github_pull(number):
    """A pull request in this repository, via the REST API in CI; else None."""
    import urllib.request
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not repo or not token:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/pulls/{number}",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def stacked_into(identity, expected, head_ref, pull_of, root=".", head="HEAD", path=None):
    """ADR-0040: a Verifier's PR merges into the migrator's branch, so the migrator's PR carries a return that
    names the Verifier's PR. It counts when that PR is in this repository, merged, based on this PR's head
    branch, and the return at this PR's head is the one it merged (its head commit's blob)."""
    if not identity or not head_ref or identity[:1] != expected[:1]:
        return False
    other = pull_of(identity[1])
    if not other or not other.get("merged_at") or (other.get("base") or {}).get("ref") != head_ref:
        return False
    sha = (other.get("head") or {}).get("sha")
    def blob(rev):
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", f"{rev}:{path}"],
                           capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    return bool(sha and path and blob(sha) and blob(sha) == blob(head))


def check(body, files, root=".", parent_of=lambda n: None, *, base=None, head="HEAD", pr_url=None,
          head_ref=None, pull_of=lambda n: None):
    if not files:
        handoffs = added_handoffs(base, root, head) if base else []
        if handoffs:
            # M7 adopt#103: the stop hook's give-up handoff, no return; it read as a malformed PR, not a handoff
            return False, (f"this PR hands off ({', '.join(handoffs)}) without a return file, so it isn't "
                           "mergeable as it is. That is the expected state for a blocked session: the next session "
                           "or the operator picks it up from the handoff. To finish it, commit "
                           ".migration/returns/<ticket>.<role>.yaml with `handoff:` naming that file")
        return False, ("no return file in this PR: commit .migration/returns/<ticket>.<role>.yaml "
                       "(your agent's return contract plus role, ticket, issue)")
    issues = set(CLOSES.findall(body or ""))
    found = set()
    current = {}
    for f in files:
        try:
            if head == "HEAD":
                text = pathlib.Path(root, f).read_text(encoding="utf-8")
            else:
                text = subprocess.run(
                    ["git", "-C", str(root), "show", f"{head}:{f}"],
                    capture_output=True, text=True, check=True,
                ).stdout
            doc = yaml.safe_load(text) or {}
        except (OSError, yaml.YAMLError, subprocess.CalledProcessError):
            continue
        if not isinstance(doc, dict):
            continue
        current[f] = doc
        m = re.search(r"#(\d+)$", str(doc.get("issue") or ""))
        if m:
            found.add(m.group(1))
    accepted = set()
    if issues:
        # A Verifier or a fix runs on its own issue, a sub-issue of the ticket (agents/README.md): its PR closes
        # that issue while the return file names the ticket. Either counts.
        accepted = issues | {p for p in (parent_of(n) for n in issues) if p}
    mismatches = []
    rejected_identity = []
    if pr_url:
        expected = pr_identity(pr_url)
        pr_roles = roles_with_pr()
        for path, doc in current.items():
            # A role whose schema doesn't require `pr` (a Characterizer) is still held to the one it writes
            # (M7 #186: a Characterizer continuation's return named the PR below it, #182, and passed).
            if ((doc.get("role") not in pr_roles and not doc.get("pr")) or
                    doc.get("handoff") not in (None, "", "none")):
                continue
            if not identifies_same_pr(pr_identity(doc.get("pr")), expected):
                proof = None
                if base and accepted:
                    proof, rejected = superseded_attribution(base, {path: doc}, accepted, pr_url, root, head)
                    rejected_identity.extend(rejected)
                inherited = bool(base and inherited_from_merge(base, path, root, head))
                stacked = stacked_into(pr_identity(doc.get("pr")), expected, head_ref, pull_of, root, head, path)
                if proof or inherited or stacked:
                    continue
                mismatches.append(f"{path} has pr: {doc.get('pr')!r}")
    if issues and not accepted & found:
        rejected = []
        if base and pr_url:
            for path, doc in current.items():
                proof, rejected = superseded_attribution(base, {path: doc}, accepted, pr_url, root, head)
                if proof and not mismatches:
                    return True, (f"return file(s): {', '.join(files)}; superseded attribution: {proof}. "
                                  "Historical attribution is not a passing verdict; current gates still apply.")
        return False, (f"the PR closes #{', #'.join(sorted(issues))} but no changed return file has a "
                       f"matching `issue:` (the issue, or the ticket it is a sub-issue of; files: "
                       f"{', '.join(files)})"
                       + (f"; rejected historical evidence: {'; '.join(rejected or rejected_identity)}"
                          if rejected or rejected_identity else ""))
    if mismatches:
        rejected = "; ".join(rejected_identity)
        return False, (f"completed return(s) changed by this PR must identify this PR ({pr_url}); "
                       f"update {'; '.join(mismatches)}"
                       + (f"; rejected historical evidence: {rejected}" if rejected else ""))
    return True, f"return file(s): {', '.join(files)}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="e.g. origin/main")
    ap.add_argument("--event", default=os.environ.get("GITHUB_EVENT_PATH"))
    a = ap.parse_args()
    if not a.event or not pathlib.Path(a.event).exists():
        print("no event payload; nothing to check")
        return 0
    pr = json.loads(pathlib.Path(a.event).read_text(encoding="utf-8")).get("pull_request")
    if not pr:
        print("not a pull request event; nothing to check")
        return 0
    if not is_agent_pr(pr):
        print(f"not an agent PR ({pr['head']['ref']}); skipped")
        return 0
    head = (pr.get("head") or {}).get("sha")
    base = (pr.get("base") or {}).get("sha")
    if not head or not base:
        print("::error title=Return ownership context missing::PR event must include head.sha and base.sha; "
              "cannot establish changed return ownership.")
        return 1
    for label, revision in (("head", head), ("base", base)):
        exists = subprocess.run(
            ["git", "-C", ".", "cat-file", "-e", f"{revision}^{{commit}}"],
            capture_output=True,
        )
        if exists.returncode:
            print(f"::error title=Return ownership context unavailable::Event {label} commit {revision} "
                  "is not available locally; fetch full PR history and retry.")
            return 1
    configured_base = subprocess.run(
        ["git", "-C", ".", "rev-parse", "--verify", f"{a.base}^{{commit}}"],
        capture_output=True, text=True,
    )
    current = configured_base.stdout.strip() if not configured_base.returncode else ""
    # The event's base.sha is the base as of the PR's last event; the base branch may have moved on since
    # (pilot #243, #229, #260: every merge to main made open PRs fail here). Moving forward is fine: the
    # diff is taken from the merge base. Only a base the event's commit isn't part of is inconsistent.
    advanced = bool(current) and current != base and subprocess.run(
        ["git", "-C", ".", "merge-base", "--is-ancestor", base, current], capture_output=True).returncode == 0
    if not current or (current != base and not advanced):
        print(f"::error title=Return ownership context inconsistent::Configured --base {a.base!r} does not "
              f"resolve to event base.sha {base} or a commit after it; refresh the event/base checkout and retry.")
        return 1
    if advanced:
        print(f"base moved on since the PR's last event ({base[:7]} → {current[:7]}); comparing from the merge base")
        base = current
    files = changed_return_files(base, head=head)
    record_problem = session_record_problem(added_session_records(base, head=head),
                                            added_finish_checks(base, head=head))
    if record_problem:
        print(f"::error title=Session record missing::{record_problem}")
    spec_problem = spec_owner_problem(changed_spec_files(base, head=head), files)
    if spec_problem:
        print(f"::error title=Spec changed by the wrong role::{spec_problem}")
        return 1
    drafts = deleted_draft_problems(base, head=head)
    for problem in drafts:
        print(f"::error title=Quirk draft deleted without being opened::{problem}")
    if drafts:
        return 1
    map_problem = decision_map_problem(base, os.environ.get("GITHUB_REPOSITORY"), head=head)
    if map_problem:
        print(f"::error title=No decision map before planning::{map_problem}")
        return 1
    adopted_problem = adopted_to_migrated_problem(base, head=head)
    if adopted_problem:
        print(f"::error title=Adopted capability migrated before acceptance::{adopted_problem}")
        return 1
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import owned_files
    for problem in owned_files.record_problems(base, head):
        print(f"::error title=Finish-check record rewritten::{problem}")
        return 1
    owned = owned_files.problems(base, head)
    for problem in owned:
        print(f"::error title=A role's file changed by another session::{problem}")
    if owned:
        return 1
    event = json.loads(pathlib.Path(a.event).read_text(encoding="utf-8"))
    default = ((event.get("repository") or {}).get("default_branch")) or "main"
    if (pr.get("base") or {}).get("ref") not in (None, default):
        # A stacked PR (a Verifier or fix session on another PR's branch) never lands by itself: it is folded
        # into the PR below it, and only the PR into the default branch lands. Pilot BK-05A: each fix session
        # re-pointed the shared return's `issue:`/`pr:` to itself, which broke the PR below it, and a session
        # can't know its PR number before the PR exists. So a stacked PR must commit a return file; its
        # identity (issue, PR) is checked on the landing PR, against every version in the stack's history.
        if not files:
            print("::error title=Return contract invalid::no return file in this PR: commit "
                  ".migration/returns/<ticket>.<role>.yaml. See afs-migration-contract → Return files.")
            return 1
        print(f"stacked PR into {pr['base']['ref']}: return file(s) {', '.join(files)} committed; issue and PR "
              f"identity are checked on the PR into {default}")
        return 1 if record_problem else 0
    ok, msg = check(pr.get("body") or "", files, parent_of=github_parent,
                    base=base, head=head, pr_url=pr.get("html_url"),
                    head_ref=(pr.get("head") or {}).get("ref"), pull_of=github_pull)
    if pasted_contract(pr.get("body") or ""):
        # A warning, not a failure: a follow-up session cannot edit the description to fix it.
        print("::warning title=Return contract pasted into the PR description::Link to "
              ".migration/returns/<ticket>.<role>.yaml instead of pasting it; the pasted copy goes stale when "
              "the file changes.")
    if ok:
        print(msg)
        return 1 if record_problem else 0
    print(f"::error title=Return contract invalid::{msg}. See afs-migration-contract → Return files.")
    return 1


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
