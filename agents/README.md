# Role agents

GitHub Copilot custom agents (`*.agent.md`) for the ten roles in
[docs/architecture.md §4](../docs/architecture.md#4-agent-roles). Bootstrap copies them, pinned, into each
target repo's `.github/agents/` (ADR-0008). They run locally (VS Code / Copilot CLI) or remotely (assign an
issue to the Copilot coding agent and pick the agent). From a local orchestrator session, `afs-where <role>` says which and `afs-dispatch-cloud` does the assignment (ADR-0110):
roles that run tests go to the Copilot coding agent when the machine can't run the test services.

| Agent | Layer | Phase | Writes |
|---|---|---|---|
| [`afs-program-orchestrator`](afs-program-orchestrator.agent.md) | L0 | all | tracker, `.migration/` decisions; at intake, the setup PR (`afs-bootstrap` skill, ADR-0046); every slice's ticket loop and acceptance (`afs-slice-acceptance`, ADR-0050) |
| [`afs-analyst`](afs-analyst.agent.md) | L1 | 2 | graphs, ledger, risk map |
| [`afs-characterizer`](afs-characterizer.agent.md) | L1 | 3 | characterization suite, ledger evidence |
| [`afs-planner`](afs-planner.agent.md) | L1 | 4 | draft slice plan |
| [`afs-migrator`](afs-migrator.agent.md) | L2 | 5 | target code, one PR per ticket, self-verified (ADR-0045); data / UI / messaging tickets add the `afs-specialty` skill (ADR-0042) |
| [`afs-verifier`](afs-verifier.agent.md) | L2 | 5 | tests and a verdict (never production code); audits and evals only since ADR-0045 |
| [`afs-auditor`](afs-auditor.agent.md) | L1/L0 | 6–7 | audit reports and gap tickets (read-only) |

## Where each role can run
A remote session (Copilot coding agent) can read the repo and the source, run commands, and push
commits to its own branch and PR. It cannot reliably comment, create or label issues, assign issues, or
edit its PR description after opening it, and it has no user token. So:

- **Tracker writes and dispatch** (assigning a ticket to Copilot with a custom agent, opening quirk and
  gap issues, blocking edges, labels, merges) belong to whoever holds a user token: the Program
  Orchestrator locally, or the operator.
- **Everything a remote agent must leave behind is a committed file** — return file, handoff, quirk
  drafts, run journal (`afs-migration-contract` → Durable outputs). The dispatcher reads those files,
  turns quirk drafts into issues, and links them.
- **Verifier on someone else's PR** (an audit the operator asks for; Migrator work is self-verified,
  ADR-0045): open a **verification issue** for it, "Verify <ticket> (PR #N)", as a
  sub-issue of the ticket, and assign *that* to the Copilot coding agent with `afs-verifier` and
  `base_branch` set to the PR's head branch. Its PR targets that branch and carries its tests, run journal
  and `<ticket>.afs-verifier.yaml`. Never re-assign the work ticket itself. Copilot connects every PR to
  the issue it was assigned from, and merging a connected PR closes that issue *on any branch*, so a
  re-assigned ticket closes when the Verifier's PR lands on the work branch, before the work reaches
  `main` (pilot HR-04A/B). A stacked merge can still close the work ticket; the AFS ticket guard reopens
  any ticket whose fixing PR into `main` is still open (ADR-0029).
- **Changes after a review, or finishing interrupted work:** dispatch a fresh worker on its own fix issue ("Fix <ticket> findings (PR #N)",
  a sub-issue of the ticket) with `base_branch` set to the work PR's head branch. An `@copilot` mention on
  the PR may continue the session or may be ignored (pilot HR-04C: two mentions never started one), and
  a fresh session from the findings is the rule anyway ("restart, don't stretch"). `afs-dispatch-cloud ROLE
  --parent <ticket> --base <work branch>` dispatches it, and `afs-merge continuation` merges its PR into the work
  branch.
- **Merging (ADR-0047):** `afs-merge verifier --repo <r> --pr <n>` merges an audit Verifier's PR into
  the work branch with `git merge --no-ff`; `afs-merge work --repo <r> --pr <n>` merges a work PR into the
  default branch only when it isn't stacked, nothing is stacked on it, every check is green and the
  verified-merge check passed. It never uses `merge-async`, which merged a whole stack into `main` (pilot
  HR-04C).
- **Stacked-PR CI:** after a merge or revert on the default branch, `stack_refresh.py` refreshes every
  stacked PR, parents first and at any depth (ADR-0038). `check_stack_base.py` blocks the other
  harness-check jobs until both ancestry checks pass.
- **Superseded returns:** a later run may update the same ticket/role return to its own issue and PR.
  Keep that provenance intact. The return-contract check can use a schema-valid committed version
  from this PR's own base-to-head history, at a still-changed return path with the same ticket/role,
  to prove this PR's original attribution. It prints the proof commit; it does not treat an old
  verdict as current acceptance. Never remove a closing reference merely to silence the check.
- Copilot PRs' workflow runs may wait for approval; a push by a human or L0 runs CI on them.

## Conventions (checked by `tests/test_agents.py`)
- Every agent first loads `afs-migration-contract`, then runs `afs-setup-check`.
- **Skills** lists exactly the skills `skills.lock.json` assigns to the role; agents load each only when a
  step needs it (ADR-0015).
- Sections: Inputs, Skills, Procedure, Rules, Return contract (a YAML block; the agent commits it as
  `.migration/returns/<ticket>.<role>.yaml`, validated by `schemas/return.schema.json`, generated from
  these blocks by `tools/gen_return_schema.py`).
- Files stay under 9,000 characters.
