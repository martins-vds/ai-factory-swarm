# ADR-0113: A slice plan is approved by merging its PR

Status: accepted (M7, 2026-12-30)

## Context
The contract says to write no target code before the slice plan is approved. Nothing said what an approval is.

On the stand-in's data slice, the Planner's plan PR (#278) was reviewed and merged by the operator, and its tickets
were published and dispatched. But the plan file itself said *"Draft … implementation is not authorized by this
plan"*. That was the Planner's own wording, written while the orchestrator ran it alone. The Migrator for BCD-103
(#281) read that sentence, found no other approval record, and correctly stopped. On the write slice, approval had
only been implied by publishing the tickets.

## Decision
1. **The approval is the merge.** A slice plan is approved when the PR that adds it (`.migration/plan/<slice>.md` and
   its `.tickets.yaml`) is merged into the default branch with the human sign-off check passing. A later PR that
   changes the plan is approved the same way.
2. **A plan says nothing about its own authorization.** The Planner writes no "draft", "approved" or "not authorized"
   statements into the plan file. Whether it is approved is the state of its PR, not text in the file.
3. **A published ticket from a merged plan is approved work.** A Migrator, Characterizer or Verifier given a ticket
   published from a plan on the default branch does not ask for approval again. It stops only when the plan isn't
   on the default branch, or when the ticket asks for something outside it.

## Consequences
- No new file or field. The merge, with its sign-off, is already recorded and auditable.
- A plan text that still carries an authorization statement from before this ADR has no effect. The next Planner
  session on it removes the statement.
