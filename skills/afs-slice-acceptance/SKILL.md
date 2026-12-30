---
name: afs-slice-acceptance
description: How the Program Orchestrator accepts a slice once all its tickets are merged — the acceptance gates run, the Auditor, the evidence report, the ticket reconciliation (generated with reconcile_epic.py), the human side-by-side check and its sign-off or deferral rules, and the acceptance return. Load it when every ticket of a slice is merged. Replaces the Slice Coordinator's acceptance steps (ADR-0050).
---

# Slice acceptance

The Program Orchestrator runs this when every ticket of a slice is merged. It replaces the Slice
Coordinator's steps 5 and 6 (ADR-0050); the sign-off and deferral rules below are ADR-0031's and
ADR-0036's, unchanged. The acceptance gates are in `afs-migration-contract` → references/gates.md
("Slice acceptance"). Load `afs-evidence` for the report, `afs-ledger` to reconcile the slice's entries,
and `afs-quirk-ticket` for quirks acceptance finds.

## 1. Acceptance
**Slice acceptance** (all tickets merged): end-to-end characterization, differential checks (tier A)
or checks against specs, full mutation run, capability coverage (dispatch `afs-auditor` for gate 7),
ledger reconciled, evidence report written. A slice with a customer spec also gets its spec mutation
report (`afs-mutation --all --spec` through `afs-run`, ADR-0063): record its score as
`spec_mutation_score` in the report, link `.migration/evidence/mutants/<ticket>.spec.md`, and list each
survivor as a behaviour the customer's cases don't pin down. It is a report, not a gate. For C# it runs a sample of source mutants (`--max-mutants`, default 20; each spec run stops at its first failing case), each
building and starting the host, so allow time for it: the run prints its estimate after a baseline spec run. When it reports `score=n/a reason=no-runner-for-language` (a language with no spec runner) or `reason=services-unavailable` (the test services can't run on this machine, `afs-where`), or `reason=over-session-budget` (its estimate is over a cloud session's budget, 30 minutes unless `AFS_SPEC_MUTATION_BUDGET_MINUTES` says otherwise, so it wasn't started), record `spec_mutation_score: n/a` with that reason as not measured and disclose it in the report; it is not an acceptance gap, no gap issue is filed for it, and it never blocks the acceptance PR (M7, adopt ABW-304). For a measured score there, the operator dispatches **AFS spec mutation report** (`afs-spec-mutation.yml`, GitHub's x64 runner, the acceptance ticket as input) and its `AFS-RESULT` line is quoted in a follow-up. **For C#, dispatch that workflow together with the acceptance run, before the Auditor:** a sampled C# spec mutation report runs for hours (M7 stand-in: about 3.5 h in CI) and never fits a cloud session, so the Auditor quotes the workflow's result instead of running it. Then request the human side-by-side check
(`human_check: requested`). Point the checker at the acceptance run's `exchanges/spec-*.json` on its
`afs/acceptance/<run>-<attempt>` branch: the target's own requests and responses from the spec step (HTTP adapter),
to compare with the legacy recordings, so the check can be done on a machine that can't run the target.
**The sign-off is the approver's review, never your line (ADR-0031).** When the human reports the
check passed, commit your acceptance return with `human_check: passed` on a PR that you (or the Copilot coding
agent) opened against the default branch, never stacked on the Auditor's PR: that one merges first, and `afs-merge`
has no mode for an acceptance PR on top of it (adopt#28/#29). Ask an approver from the profile's `signoff.approvers` to **approve that PR**. The
AFS human sign-off check stays red until an approver approves the PR's current head commit; a later
push makes the approval stale. Never submit, request on someone's behalf, or relay a review or a
sign-off yourself, even when you hold the approver's GitHub login. If they report problems, set
`human_check: issues` and link each one.
**Delegation (ADR-0115).** An operator may delegate the human check to an AI session only to validate and harden
the harness, never in a real migration. A delegated check opens with the delegation line, says no person took part,
and is never recorded as a person's comparison or sign-off.
**Deferral (ADR-0036).** If the operator says to defer the check, record `human_check: deferred` with
`human_check_issue: <link>` (an open issue assigned to an approver that lists exactly what to compare)
and `human_check_due: <YYYY-MM-DD>` (7 days by default, at most 30), on a PR an approver approves, as
for `passed`. A deferral lets dependent slices proceed; the slice epic stays open until `passed`. Never
defer on your own.
**Before dispatching the Auditor**, the dispatcher starts one **AFS acceptance gates** run on `main`
(ADR-0035). It builds the target graph for that exact commit, gates it, and runs full mutation; the
Auditor audits that run's commit. No target-graph PR is needed, and later merges don't invalidate it:
`afs-acceptance verify` checks the run in a worktree of its own commit when only audit outputs, the harness,
workflows or session records changed since. Any other change since needs a new run.
**An in-session Auditor works in its own worktree** of that run's commit: make it with
`afs-worktree add <path> --commit <run commit> [--branch <auditor branch>]`, which links the pinned `.source` into it
(checked against `source.lock`) so the Auditor's setup passes, and remove it with `afs-worktree remove <path>` when the
Auditor's PR is open. Never hand-build that worktree.
Only a stale **source** graph (a re-pinned `source.lock`) needs afs-understand `side=source` and its PR
first. Remote sessions can't run workflows, so starting the run is the dispatcher's step.

## 2. Ticket reconciliation
**Ticket reconciliation (ADR-0030), before completing the slice or closing its epic.** After
the work has reached `main`, ensure every related work, fix, verifier and bootstrap issue is linked
beneath the slice epic, then enumerate its descendants; do not include unrelated slices or
decision-map/research issues. Generate
`.migration/evidence/ticket-reconciliation/<epic>.yaml` with `reconcile_epic.py --repo <r> --epic <n>`
(ADR-0049): it first links under the epic any work issue (one with an `AFS-SCOPE:` line) that names the epic but isn't under it, such as a fix ticket you filed for an Auditor gap, so name the epic (`#<n>`) in every fix ticket you file; then it writes each disposition it can prove and marks the rest `needs_review`. The check fails while a work issue that names the epic is left outside it. Review every
entry, fill in each `needs_review` one, remove that key, then commit. Each issue has exactly one disposition: `completed` with landing PR(s) and committed
role return(s), `superseded` with a replacement issue plus the closed-unmerged failure PR and that
role's own failed return (or, for a session killed before it could write one, `failure.session_run`: its
own cancelled, timed-out or failed agent run; for a session that stopped and handed off, `failure.handoff`:
the `.migration/handoffs/<ticket>.md` its PR committed, with blockers; that PR may have merged), `withdrawn`
(a person's ruling closed it with no replacement: `ruling:` links that comment; never yours to write),
`human-check` (the deferred human check issue, closed as completed by a person's comparison: `comparison:` links
that comment; never yours to write), or
`retained-open` with actual outstanding work and blocker. A completed
return must identify this issue directly or through same-path, same-ticket/role committed history; its
owning PR must be cited and contain that return. A continuation child that wrote its parent ticket's
return cites its own landing PR; the snapshot that PR landed is its evidence. A stacked spec (a Characterizer's spec
the target passed only once a Migrator ticket stacked on its branch landed) is `completed` when it cites both
returns: they must have landed in the same commit, the Migrator's passing, or the Migrator's later, recording
`gates.spec: 0` or `ci` (a sequential spec: the spec ticket landed first and the Migrator ticket it blocks made it pass). A spec-only Characterizer change
(`suite.cases: 0`, `passing: "n/a: ..."`) needs no cases of its own. A closed-unmerged PR counts as completed only when
its exact head is in `main` ancestry; a later carrier PR may provide that landing. A return file, green
check or closed PR alone is not landing or acceptance evidence.
Preserve unchanged pre-rule null-PR returns only through the validator's existing Git-history proof,
with an exact snapshot in a cited landed PR and a passing role outcome; never rewrite inherited outputs.
Your own acceptance ticket, and any issue your PR closes, is `completed` with your PR: your PR's CI checks the file
as if it were merged (`ticket_guard.py --reconcile-epic <epic> --as-if-merged <PR>`; sessions have no
GitHub token to run it, so read that job's errors). Commit the report on `main` through human review. The AFS map-fog workflow checks it before the
existing return-file gate; missing or invalid reconciliation reopens the epic and suppresses fog
re-walk. The checker never closes work issues. A retained-open descendant remains open and continues
to block epic closure under ADR-0024.
## 3. The acceptance return
Commit it as `.migration/returns/<acceptance-ticket>.afs-program-orchestrator.yaml`, with your usual
orchestrator return plus an `acceptance` block. Every acceptance field goes **inside** the block, none at
the top level: the sign-off checks read only the block, and `validate.py` refuses anything else (ADR-0059). `check_signoff.py` and `check_slice_returns.py` read the
block, as they read a retired Slice Coordinator's return:
```yaml
acceptance:
  slice: <name>
  tickets: {total: <n>, merged: <n>, open: <n>, blocked: ["<link: blocker>"]}
  report: <.migration/evidence/<slice>/report.md>
  gates: <all-green, or the failing gate names>
  mutation_score: <0-1>
  coverage_gaps: <n>
  human_check: <requested | passed | issues | deferred>
  human_check_issues: [<link>]        # with issues
  human_check_issue: <link>           # with deferred: the open issue, assigned to an approver
  human_check_due: <YYYY-MM-DD>       # with deferred: 7 days by default, at most 30
  quirk_tickets: [<link>]
```
