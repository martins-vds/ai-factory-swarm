# ADR-0110: Dispatch follows what the machine can run

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-24
- Source: M7 (#329), the .NET stand-in's write slice; builds on ADR-0085 (local workers), ADR-0086 (platform
  check), ADR-0106 (afs-orchestrate)

## Context
The orchestrator's session now starts the test services (ADR-0106 amendment). On WSL's arm64 machine the
target's database, SQL Server 2022, has no arm64 image. Its ARM-capable relative, Azure SQL Edge, was retired in
September 2025. So setup failed, and the orchestrator never started. The operator's guidance: arm64 machines
won't be the norm and amd64 will, but the harness should detect what it can run locally and route the rest to
the Copilot cloud agent (amd64).

Until now, choosing local or cloud for each agent was the orchestrator's judgment.

## Decision
- **Detect once.** `afs-orchestrate` checks whether the profile's test services can run on this machine: Docker
  present, and `afs-services platforms` (single- and multi-arch images) passing.
  - If they can, it starts them as before.
  - If they can't, the session starts without them, with `AFS_LOCAL_SERVICES=unavailable` and the reason in
    `AFS_LOCAL_SERVICES_REASON`. Otherwise `AFS_LOCAL_SERVICES=ok`.
  - Any other services failure still stops setup.
- **Route deterministically.** `afs-where ROLE` prints `where=local` or `where=cloud` with the reason.
  - Roles that run no tests in their session (`afs-services`' `NO_LOCAL_TESTS`: orchestrator, Planner, Analyst,
    Auditor) are always local.
  - Characterizer, Migrator, Specialist Migrator and Verifier go to the Copilot coding agent when the services
    are unavailable.
  - The orchestrator dispatches where it says, and `agents/README.md` points to it.
- **Gates say what they skipped.** With `AFS_LOCAL_SERVICES=unavailable`, outside CI, `afs-gates` skips the gates
  that run the tests (tests, spec, CRAP, mutation on changed code), names each one, and reports
  `skipped=` in its result line. They aren't failures. CI never skips, so the PR's Gates check still runs every
  gate.

## Consequences
- An arm64 laptop can run the orchestrator, the Analyst, the Planner and the Auditor locally. Test-running work
  goes to the cloud agent without the orchestrator having to judge it.
- On amd64, nothing changes.
- A misrouted local agent can't merge untested work: the gates it skipped run in CI.
- An alternative for arm64 is to point Docker at a remote amd64 host (`DOCKER_HOST` or a Docker context). Then
  the services run and nothing is routed. That's operator infrastructure, and this design works alongside it.

## Amendment: the cloud dispatch is a tool
On its first cloud dispatch, the orchestrator was pointed to `agents/README.md`, which isn't installed in
targets. It improvised `gh agent-task create`. The Characterizer ran, but its PR (stand-in #80) was tied to no
issue and authored by the operator.

`afs-dispatch-cloud ROLE --issue N` now does the documented assignment: the issue is assigned to
`copilot-swe-agent[bot]` with `agent_assignment.custom_agent` set to the role, `base_branch`, and optionally
`model`. With `--parent N --title T --body-file F`, it first opens the ticket and links it as a sub-issue.
`afs-where`'s cloud answer names the command, and the orchestrator's rule says to use it.

## Amendment: a ticket's inputs are checked before it's dispatched
Three Characterizer continuations in a row (stand-in #106, #110, #112) stopped in their first minute on
`check_inputs.py`, and the orchestrator dispatched another after each:
- #106: the ticket named `.migration/handoffs/101.md`, which sat on an unmerged stacked branch, not on the base.
  `check_inputs` had skipped handoffs as "outputs", so the agent found the gap by hand.
- #110: the base branch's name in backticks was reported as a missing file.
- #112: `references/spec.md`, a skill-relative doc, was reported as a missing file.

So:
- `check_inputs.py` accepts a git branch the clone or `origin` has, and a doc found under `.github/skills/*/`
  or the harness. A named handoff is an input. `--ref REF` checks a commit's tree, not the working tree.
- `afs-dispatch-cloud` runs that check against `origin/<base>` before it opens or assigns anything, and refuses
  with the missing paths. A broken ticket fails at dispatch, not in a paid cloud session that stops at once.
  Paths the agent will create go in `--ignore`.

## Amendment: local workers follow the same rule
For the Planner's plan amendment (stand-in #143), the orchestrator used `afs-worker` (ADR-0085), not an
in-session sub-agent. The worker's setup always ran every step, including `services`. On the ARM machine,
`afs-services up` refused the amd64-only SQL Server, and the session ended before the Planner started, though
the Planner runs no tests. Separately, `afs-worker once --issue 143` used the default config, which targets
another repository.

So:
- A worker session for a role in `NO_LOCAL_TESTS` runs every setup step but `services` and `snapshot`, and its
  agent gets `AFS_LOCAL_SERVICES=unavailable`, so `afs-gates` skips and names the service gates.
- For a test-running role, the worker checks `afs-services platforms` before setup. If the services can't run
  here, the session ends with "not run here: … dispatch it to the Copilot cloud agent", not a setup failure.
- `afs-worker --issue N` run from a clone uses that clone's repository. It refuses a config that doesn't target
  that repository, rather than look up N somewhere else.
