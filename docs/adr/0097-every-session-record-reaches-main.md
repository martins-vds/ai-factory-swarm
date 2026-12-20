# ADR-0097: Every local session's cost record reaches main

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-20
- Source: the operator's question on credits, after synthetic LI-AUDIT2 and LI-ACCEPT2; amends ADR-0021 and ADR-0082

## Context
A local session's cost record (`.migration/costs/<session>.json`) holds its AI credits from Copilot's exit
summary. The worker commits it to the session's branch, so it reaches `main` only when that PR merges. Three
synthetic sessions didn't, together 29.18 credits:
- LI-AUDIT2's first run pushed nothing, so its record never left the machine.
- LI-AUDIT2's first rerun handed off; its PR #245 was closed as superseded.
- LI-ACCEPT2's first run handed off; its PR #257 was closed after the harness fix.

The cost report and the dashboard undercount exactly the sessions that went wrong, the ones most worth seeing.

## Decision
- **Every local session's record also goes to its own branch, `afs/costs/<session>`.** After a session, the
  worker pushes each of its records there, whatever happened to its PR. The branch is one commit on the default
  branch that adds only that record. It is built with git plumbing, so the session's checkout and index are
  untouched. A record already on the default branch isn't pushed again.
- **`afs-costs collect`** brings in records from those branches that aren't on HEAD yet. The AFS costs workflow
  runs it daily, before rebuilding the report, so the records land with its PR.
- **`--delete-landed`** deletes a branch once all its records are on `main`.

## Consequences
- Every session counts, delivered or not. A delivered session's record lands with its PR first, and its
  costs branch is deleted on the next run.
- Records reach `main` a day late at most, through the costs PR.
- Cloud sessions are unchanged: the Copilot coding agent commits its record on its own PR (ADR-0021).
