# ADR-0049: Ticket reconciliation is generated, then reviewed

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-11-19
- Amends: ADR-0030 (who writes the reconciliation file)
- Source: [agent-topology review](../reviews/agent-topology-review.md), finding 3; [plan](../reviews/agent-topology-plan.md),
  phase 3c

## Context
ADR-0030 has the Slice Coordinator write `.migration/evidence/ticket-reconciliation/<epic>.yaml` by hand.
`ticket_guard.py --reconcile-epic` then checks it, using evidence it computes itself: landing PRs in the
default branch's history, and role returns that attribute to each issue. Writing by hand what a tool
already computes cost several rounds per slice of fixing a file until the check accepted it.

## Decision
1. **`tools/reconcile_epic.py`** writes the file from the same evidence.
   - **Completed issues:** each merged PR that an issue's timeline cites is paired with each role return
     it changed. `ticket_guard.completed_evidence_problems`, the function the check runs, decides which
     pairs are the issue's evidence, so the writer and the check share one implementation and can't
     disagree.
   - **Unproven issues:** an issue it can't prove, and every open or not-planned issue, is written with
     `needs_review: <why>` and empty fields, so the check keeps failing until a person decides.
2. **The coordinator reviews; it no longer writes.** It runs the tool, reviews every entry, fills in and
   clears each `needs_review`, and commits. A person still closes issues. The tool never closes anything.

## Consequences
- On synthetic epic 58 (loan-catalog), the tool proved all four issues with no review needed.
- The closing workflow and the check are unchanged.

## Amendment (M7): work that names the epic but isn't under it
On the .NET stand-in, the Auditor's fix ticket (#57) was filed and dispatched with "parent #33" in its text but
never linked under epic #33. The acceptance PR's reconciliation passed with two tickets, and the gap only showed
after the merge. The skill said to link every related issue; nothing checked it.

- `ticket_guard.unlinked_work` reads the epic's timeline. Each same-repository issue that mentions the epic and
  has an `AFS-SCOPE:` line (the dispatch contract, so it's work) but isn't a descendant is a reconciliation
  problem. Rulings, quirks and decision issues have no `AFS-SCOPE:` line, so they don't count. Neither do PRs,
  other repositories or research-labelled issues.
- `reconcile_epic.py` first links each such issue under the epic, so the right thing is the generator's default.
  `--dry-run` only reports them.


## Amendment (M7, BookCatalog write reconciliation)
- **Continuation chains.** A ticket continued as a sub-issue of a sub-issue (BWC-102: #131 → #139 → #147 → #149;
  BWC-104: #132 → #156 → #161; #165 → #173) ends with a return that names the deepest issue. Only a parent or a
  sibling was attributed, so every ticket above the last link was left `needs_review` although each merged
  through `afs-merge` with green checks. A return naming another issue in the same chain below the slice epic now
  counts when one is a sub-issue of the other at any depth, every issue on the chain is closed as completed, and a
  cited PR closes the lower end. Its landing and outcome are checked as before. `reconcile_epic.py` tries each
  proven entry in an unproven ticket's chain (`with_lineage`).
- **Ledger-only Characterizer returns.** A Characterizer ticket that only changes ledger entries (#166: UI entries
  deferred under a ruling) runs no cases. With no suite run, no spec cases, a non-empty `ledger_updated` and no
  handoff, its outcome passes. The return contract already accepted it.
- **A landed handoff and a withdrawn ticket (same review).** A superseded ticket's blocker handoff may have merged
  as a record (#101, #116), so a merged failure PR is accepted when `failure.handoff` is its evidence. A ticket a
  person ruled out with no replacement (#167, "not measured, not an acceptance gap") is `withdrawn`: closed as
  not planned, with `ruling:` linking a person's comment on that issue, which the check reads.
- **A closed human-check issue (#163).** The deferred human check (ADR-0036) is a sub-issue of the epic with no PR
  or return; a person's comparison closes it. `disposition: human-check` needs closure as completed and
  `comparison:`, a person's comment on that issue. The slice's sign-off is still the approver's review of the
  acceptance return.
