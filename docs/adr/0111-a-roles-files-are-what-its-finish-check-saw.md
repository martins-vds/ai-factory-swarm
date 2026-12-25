# ADR-0111: A role's files are what its finish check saw

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-25
- Source: M7 (#329), the .NET stand-in's write slice; builds on ADR-0034 (the finish check) and ADR-0106

## Context
A session writes only its own role's files. The finish check enforced that for return files on the session's
own branch. On stand-in #128, though, the local Program Orchestrator edited the Planner's plan, ticket file,
return and handoff after the Planner had finished, and committed them. The corrections were right, but they
were another role's artifacts. Nothing caught it:
- The orchestrator has no ticket, so its finish check lets it stop without checking.
- A local orchestrator runs the agents it dispatches as sub-agents in its own process, in the same clone and
  environment, so neither commits nor environment can tell the Planner's work from the orchestrator's.
- Commits carry no role trailer.

A second gap: the orchestrator's handoff path left its run journal untracked in the shared clone, and the next
session's finish check (the Planner's) stopped on uncommitted work that wasn't its own.

## Decision
- **The evidence is the finish check.** When `afs-finish-check` passes, as the hook or by hand, it records
  `owned` in its evidence file: the git blob of each file this branch changed that its role owns (`owned_files.py`).
  - Every role owns its return and handoff.
  - The Planner also owns `.migration/plan/` and `.migration/slices/`.
  - The Characterizer owns `.migration/spec/` and the recorder's request files.
  - The Analyst owns `.migration/risk-map/`.
- **The check.** `check_return_contract.py`, on agent PRs and in preflight, fails a PR in which an owned file
  differs from the blob its latest passing check recorded, unless a later passing check by that role recorded
  the new content. The message says to revert the change and send it back to that role as a continuation.
  - A file the base branch has with the same content (merged in) isn't a change.
  - A file no check recorded makes no claim.
- **The records reach the PR.** At session end, `afs-orchestrate` commits the session's finish-check evidence
  and run journals to the branches it opened, with its cost record. Its journals no longer stay untracked.
- **Another session's untracked records aren't this session's work.** The finish check's uncommitted-work rule
  skips untracked journals, returns and handoffs for other tickets.
- `afs-migration-contract` says plainly: never change another role's files, even to correct them.

## Consequences
- An orchestrator that "fixes" a role's output after the role finished fails the PR, so the fix goes back to the
  role, where its own checks run.
- The rule covers what a passing finish check recorded. A role that never ran its finish check leaves no claim;
  ADR-0034 already requires that check before stopping.
- Running local roles as separate processes (`afs-worker`, ADR-0085), which would let commits themselves carry the
  role, remains an option. This doesn't depend on it.
