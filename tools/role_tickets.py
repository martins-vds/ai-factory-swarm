"""Which ticket a role PR's merge closes: one rule for `afs-merge work`, which closes it, and
`ticket_guard --as-if-merged`, which must agree (M7, adopt#28; WSL's nit on #429).

A merged role PR into the default branch closes the ticket each return file it added names (`issue:`), when:
- the issue is in this repository and still open;
- it is a sub-issue, a ticket, never an epic or a slice. An Analyst runs on the epic before any ticket exists, and a
  later slice isn't planned yet, so "no open sub-issues" can't tell done from not planned (WSL on #425). An issue a
  worker ran (an `afs:worker:*` or `afs:delivered` label) is a ticket too, with or without a parent: M7 adopt#83, a
  top-level final-audit ticket, stayed open after its delivered PR #97 merged;
- it has no open sub-issues of its own, and nothing still blocks it (`blocked_by`): then its work goes on, and it is
  reported instead;
- the return finished its job: a `verdict` other than `complete` or `pass` (an Auditor's `gaps-remain`, a Verifier's
  `fail`) leaves the ticket open. M7 (adopt#43): a gaps-remain audit would have closed the acceptance ticket.
"""
import re

RETURNS = re.compile(r"\.migration/returns/[^/]+\.ya?ml")
RETURN_ISSUE = re.compile(r"""(?m)^issue:\s*["']?([\w.-]+/[\w.-]+)#(\d+)["']?\s*$""")
VERDICT = re.compile(r"""(?m)^verdict:\s*["']?([^"'\s#]*)["']?""")
FINISHED = {"complete", "pass"}


def added_returns(files):
    """The return files a PR's file list (GitHub's `pulls/N/files`) adds."""
    return [f["filename"] for f in files if isinstance(f, dict) and f.get("status") == "added"
            and RETURNS.fullmatch(f.get("filename") or "")]


def return_issue(text, repo):
    """The issue number a return names, if it is in `repo`."""
    m = RETURN_ISSUE.search(text or "")
    return int(m.group(2)) if m and m.group(1).lower() == repo.lower() else None


def unfinished(text):
    """The return's verdict when it isn't a finished one (`complete`, `pass`), else None. A return with no verdict
    (most roles) is finished when it merges."""
    m = VERDICT.search(text or "")
    if not m:
        return None
    v = m.group(1).strip().lower()
    return None if v in FINISHED else (v or "null")


WORKER_LABELS = ("afs:worker:", "afs:delivered")


def worker_ticket(issue):
    """An issue a worker claimed and ran: a ticket by construction, never an epic or a slice."""
    names = [l.get("name", "") if isinstance(l, dict) else str(l) for l in issue.get("labels") or []]
    return any(n.startswith(WORKER_LABELS) for n in names)


def disposition(issue, text=None):
    """"close", "keep" (open sub-issues, open blockers or an unfinished verdict: report it) or None (closed already,
    or an epic or slice)."""
    if (issue or {}).get("state") != "open" or not (issue.get("parent_issue_url") or worker_ticket(issue)):
        return None
    subs = issue.get("sub_issues_summary") or {}
    deps = issue.get("issue_dependencies_summary") or {}
    if (subs.get("total") or 0) > (subs.get("completed") or 0) or (deps.get("blocked_by") or 0) > 0:
        return "keep"
    return "keep" if unfinished(text) else "close"
