# ADR-0115: Delegating a human step is for harness validation only

Status: accepted (M7, 2026-12-30)

## Context
Some harness steps exist to put a person in the loop:
- the slice's side-by-side human check and its sign-off (ADR-0031, ADR-0036);
- a decision map's grilling, a live exchange with the human (`afs-wayfinder`);
- rulings on quirks, waivers and plan approval.

While the harness was validated on the M7 target repos, the operator delegated these steps to an AI session
(Claude, WSL), so every path could be exercised without a person attending each one. The delegated sessions
labelled their acts as delegated, and they found real gaps, for example a load-then-API flow no case
covered (stand-in #312). But delegation removes the human judgement those steps exist for.

## Decision
1. **Delegating a human-in-the-loop step to an AI session is allowed for one purpose only: validating and
   hardening the harness.** That means running it on stand-in or validation repos to exercise and fix the
   harness's own paths. It is never allowed in a real migration, where these steps are a person's.
2. **Every delegated act says so.** It opens with *"Operator decision, delegated to <session> by <operator>
   for harness validation"*, and it states plainly that no person took part. It is never presented as a
   person's comparison, ruling or sign-off.
3. **The guards don't change.** A delegated session can't approve a PR credited to the operator. The sign-off
   check, ticket reconciliation and `withdrawn`/`human-check` dispositions keep requiring what they did.
   Delegation records a decision; it doesn't bypass a check.

## Consequences
- A target migrated for real carries no delegated human steps. One found there is a finding against the
  migration, not acceptable evidence.
- The M7 records on the stand-in and adopt repos that carry the delegation line are validation records, not
  production acceptance.
