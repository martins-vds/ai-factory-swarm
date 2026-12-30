#!/usr/bin/env python3
"""Write a slice epic's ticket-reconciliation file from the evidence the check computes (ADR-0049, amends
ADR-0030).

  reconcile_epic.py --repo OWNER/NAME --epic N [--out PATH] [--dry-run]

Run in a clone of the target on its default branch, with full history. For every work issue under the epic
(`ticket_guard.descendants`), it writes one disposition to `.migration/evidence/ticket-reconciliation/<N>.yaml`:

* **completed:** an issue closed as completed. Each merged PR the issue's timeline cross-references is paired
  with each `.migration/returns/` file it changed, and `ticket_guard.completed_evidence_problems` (the function
  the reconciliation check runs) decides which pairs are this issue's evidence. So the writer and the check
  can't disagree. A spec ticket no single pair proves (a stacked or sequential spec) is tried with each proven
  entry of the epic, a Migrator's return being its partner, the check deciding again. A ticket continued as
  sub-issues (#132 → #156 → #161) is tried with each proven entry in its chain (`with_lineage`).
* **superseded:** an issue closed as not planned. The replacement and the failed PR can't be proven from the
  timeline alone, so the entry is written with `needs_review`.
* **withdrawn** (written by a person, never by this tool): an issue closed as not planned by a person's ruling,
  with no replacement or failed PR; `ruling:` is the URL of that comment on the issue.
* **human-check** (written by a person): the deferred human side-by-side check, closed as completed when a
  person's comparison passed; `comparison:` is the URL of that comment on the issue.
* **retained-open:** an open issue. Its outstanding work and blocker are a person's call, so the entry is
  written with `needs_review`.

First it links under the epic each work issue (one with an `AFS-SCOPE:` line) that names the epic but isn't
under it, such as an Auditor fix ticket filed during acceptance (`--dry-run` only reports them). The check
fails while any remain unlinked.

An entry the writer couldn't prove carries `needs_review: <why>`, and its missing fields are left empty, so
`ticket_guard.py --reconcile-epic` fails until a person reviews and fills them in. Nothing is guessed. Review
the file, then commit it: the check reads it from HEAD, not the working tree (until it's committed it reports
"missing explicit disposition" for every ticket). Exit 0 when every entry is proven, 1 when any needs review, 2 on a usage or API error.
"""
import argparse
import pathlib
import subprocess
import sys

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml")
except ImportError:
    pass
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ticket_guard as tg  # noqa: E402


def landing_prs(repo, number, gh=None):
    """Merged PRs that the issue's timeline cross-references."""
    gh = gh or tg.gh
    out = []
    for n in tg._issue_pull_references(repo, number):
        pull = gh(f"repos/{repo}/pulls/{n}")
        if isinstance(pull, dict) and pull.get("merged_at"):
            out.append(n)
    return out


def changed_returns(repo, prs, gh=None):
    gh = gh or tg.gh
    found = []
    for n in prs:
        page = 1
        while True:
            files = gh(f"repos/{repo}/pulls/{n}/files?per_page=100&page={page}") or []
            found += [f["filename"] for f in files if f.get("filename", "").startswith(".migration/returns/")
                      and f.get("status") != "removed"]
            if len(files) < 100:
                break
            page += 1
    return sorted(set(found))


def disposition(repo, number, issue, prove=None):
    """One reconciliation entry for an issue, and whether a person must review it."""
    prove = prove or tg.completed_evidence_problems
    state, reason = issue.get("state"), issue.get("state_reason")
    if state == "open":
        return {"number": number, "disposition": "retained-open", "outstanding": "", "blocker": "",
                "needs_review": "open issue: write the work still outstanding and what blocks it"}, True
    if reason == "not_planned":
        return {"number": number, "disposition": "superseded", "replacement": None,
                "failure": {"pull_request": None},
                "needs_review": "closed as not planned: name the replacement issue and the failed PR, "
                                "with its return, handoff or killed session run; or, if a person ruled it out with "
                                "no replacement, make it `disposition: withdrawn` with `ruling:` (that comment's "
                                "URL)"}, True
    proven, first_problems = [], None
    for pr in landing_prs(repo, number):              # the check is the oracle: keep each pair it accepts
        for ret in changed_returns(repo, [pr]):
            pair = {"number": number, "disposition": "completed", "pull_requests": [pr], "returns": [ret]}
            problems = prove(repo, number, pair, notice=lambda _: None)
            owner = owning_pr(repo, ret) if problems else None
            if problems and owner not in (None, pr):
                # The return names another merged PR as its owner (M7 #185: a continuation's return named the PR
                # below it, #182, and landed through #186); cite both, the check deciding again.
                pair = dict(pair, pull_requests=sorted({pr, owner}))
                problems = prove(repo, number, pair, notice=lambda _: None)
            if not problems:
                proven.extend((p, ret) for p in pair["pull_requests"])
            elif first_problems is None:
                first_problems = problems
    if not proven:
        return {"number": number, "disposition": "completed", "pull_requests": [], "returns": [],
                "needs_review": "; ".join(first_problems or ["no merged PR the issue's timeline cites changed "
                                                             "a role return for it"])}, True
    entry = {"number": number, "disposition": "completed",
             "pull_requests": sorted({pr for pr, _ in proven}), "returns": sorted({r for _, r in proven})}
    if prove(repo, number, entry, notice=lambda _: None):   # each pair holds; keep the first if the union doesn't
        pr, ret = proven[0]
        entry.update(pull_requests=[pr], returns=[ret])
    return entry, False


def owning_pr(repo, ret):
    """The PR a committed return names as its owner, or None."""
    try:
        doc = yaml.safe_load(subprocess.run(["git", "show", f"HEAD:{ret}"], capture_output=True, text=True,
                                            check=True).stdout) or {}
        return tg._return_pr_number(doc, repo, return_path=ret) if isinstance(doc, dict) else None
    except (OSError, ValueError, subprocess.SubprocessError, yaml.YAMLError):
        return None


def with_partner(repo, number, entry, proven_entries, prove=None, own=None):
    """A completed issue no single pair proves may be a stacked or sequential spec (M7): its own return holds
    only with another ticket's Migrator return. Try its own pairs with each proven entry of the epic, the check
    deciding as for single pairs; the first combination it accepts is the entry."""
    prove = prove or tg.completed_evidence_problems
    own = own if own is not None else [(pr, ret) for pr in landing_prs(repo, number)
                                        for ret in changed_returns(repo, [pr])]
    for pr, ret in own:
        for other in proven_entries:
            if other["number"] == number:
                continue
            candidate = {"number": number, "disposition": "completed",
                         "pull_requests": sorted({pr, *other["pull_requests"]}),
                         "returns": [ret, *[r for r in other["returns"] if r != ret]]}
            if not prove(repo, number, candidate, notice=lambda _: None):
                return candidate
    return None


def with_lineage(repo, number, proven_entries, prove=None):
    """A ticket continued through sub-issues (M7: #132 → #156 → #161) is proven by the evidence of another issue in
    its chain: try each proven entry with this issue's number, the check deciding (ticket_guard's lineage rule)."""
    prove = prove or tg.completed_evidence_problems
    try:
        above = set(tg._ancestors(repo, number))
    except (OSError, ValueError, subprocess.SubprocessError, SystemExit):
        return None
    for other in proven_entries:
        if other["number"] == number:
            continue
        try:
            if other["number"] not in above and number not in tg._ancestors(repo, other["number"]):
                continue                                   # not in this issue's chain
        except (OSError, ValueError, subprocess.SubprocessError, SystemExit):
            continue
        candidate = {"number": number, "disposition": "completed",
                     "pull_requests": list(other["pull_requests"]), "returns": list(other["returns"])}
        if not prove(repo, number, candidate, notice=lambda _: None):
            return candidate
    return None


def link_unlinked(repo, epic, gh=None, dry_run=False):
    """Link each work issue that names the epic but isn't under it (ticket_guard.unlinked_work) as a sub-issue
    of the epic, so its disposition is reconciled with the rest. Returns the numbers linked (or, dry, found)."""
    gh = gh or tg.gh
    stray = tg.unlinked_work(repo, epic, set(tg.descendants(repo, epic, gh)), gh)
    for number, issue in sorted(stray.items()):
        if not dry_run:
            gh(f"repos/{repo}/issues/{epic}/sub_issues", "-X", "POST", data={"sub_issue_id": issue["id"]})
        print(f"{'would link' if dry_run else 'linked'} #{number} under epic #{epic}: a work issue that names it")
    return sorted(stray)


def build(repo, epic, gh=None):
    issues = tg.descendants(repo, epic, gh)
    entries, review = [], 0
    for number in sorted(issues):
        entry, needs = disposition(repo, number, issues[number])
        entries.append(entry)
    proven = [e for e in entries if e["disposition"] == "completed" and not e.get("needs_review")]
    for i, e in enumerate(entries):
        if e["disposition"] == "completed" and e.get("needs_review"):
            paired = with_partner(repo, e["number"], e, proven)
            if paired:
                entries[i] = paired
    for _ in range(tg.LINEAGE_DEPTH):     # a chain proves upward one link per pass at most
        proven = [e for e in entries if e["disposition"] == "completed" and not e.get("needs_review")]
        changed = False
        for i, e in enumerate(entries):
            if e["disposition"] == "completed" and e.get("needs_review"):
                found = with_lineage(repo, e["number"], proven)
                if found:
                    entries[i], changed = found, True
        if not changed:
            break
    review = sum(1 for e in entries if e.get("needs_review"))
    return {"epic": epic, "scope": "slice-epic-descendants", "generated_by": "reconcile_epic.py (ADR-0049)",
            "issues": entries}, review


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--epic", type=int, required=True)
    ap.add_argument("--out")
    ap.add_argument("--dry-run", action="store_true", help="print the file instead of writing it")
    a = ap.parse_args(argv)
    try:
        if not tg.has_complete_history():
            print("::error::reconcile_epic needs the default branch's full history (git fetch --unshallow)")
            return 2
        link_unlinked(a.repo, a.epic, dry_run=a.dry_run)
        report, review = build(a.repo, a.epic)
    except (ValueError, OSError, subprocess.SubprocessError, SystemExit) as e:
        hint = ""
        if "HTTP 403" in str(e):
            # M7 stand-in #312: the slice Auditor ran this in its cloud session, whose token can't read sub-issues.
            # The reconciliation is the Program Orchestrator's step (afs-slice-acceptance §2), run with the
            # operator's sign-in; an Auditor reviews the committed file, it doesn't generate it
            hint = (" This credential can't read the epic's sub-issues: a cloud agent session can't. The ticket "
                    "reconciliation is the Program Orchestrator's step (afs-slice-acceptance §2), run with the "
                    "operator's sign-in and committed before the Auditor starts; hand off asking for it")
        print(f"::error title=Reconciliation failed::{e}{hint}")
        return 2
    text = yaml.safe_dump(report, sort_keys=False, allow_unicode=True)
    if a.dry_run:
        print(text)
    else:
        out = pathlib.Path(a.out or tg.RECONCILIATION_DIR / f"{a.epic}.yaml")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"wrote {out}")
    print(f"AFS-RESULT gate=reconcile-epic epic={a.epic} issues={len(report['issues'])} needs_review={review}")
    return 1 if review else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
