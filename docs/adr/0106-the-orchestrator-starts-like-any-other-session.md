# ADR-0106: The Program Orchestrator starts like any other session

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-23
- Source: M7 (#329), the first orchestrator run on the .NET stand-in; builds on ADR-0015 (RTK hook),
  ADR-0054 (no pass-through hook), ADR-0085 (local sessions start like cloud sessions)

## Context
The operator runs the Program Orchestrator from a plain clone, under their own gh and Copilot CLI sign-in (README,
step 6). The target's hooks run before every tool call: RTK's `rtk hook copilot`, and the harness's hooks, which
run under `python3` with pyyaml.

- A cloud session gets those tools from copilot-setup-steps, and a local worker session from afs-worker
  (ADR-0085). Nothing gave them to the orchestrator.
- On the operator's machine `rtk` wasn't on the PATH. Every tool call was "Denied by preToolUse hook (hook
  errored)", and the orchestrator stopped after 59 seconds, having planned nothing.
- The machine also had `python3` but no `python`, which harness agents call.
- With RTK and Python in place, the second run's setup check stopped on the profile's .NET 11: the machine had
  SDKs 8, 9 and 10.
- With setup passing, the Analyst it dispatched as a sub-agent stopped at once: there was no `.source`. A plain
  clone has none, and the Analyst may not clone the source itself.

ADR-0054 already rejected making RTK's hook pass when RTK is missing. The harness check wants the hook exactly as
`rtk init --copilot` writes it, and a silent pass hides a session running without RTK.

## Decision
The orchestrator starts through **`afs-orchestrate`**, installed with the harness:
- It runs `afs-session-setup source rtk python runtimes`. `source` checks out the pinned source read-only into
  `.source`, git-excluded, where the sub-agents it dispatches read it. The tools go into `.afs-local` in the clone. `runtimes` uses the PATH's
  SDK or JDK when it matches the profile, and otherwise installs it there. That directory is git-excluded, and
  nothing goes in the operator's home.
- It then starts `copilot --agent=afs-program-orchestrator` with RTK and the pinned Python venv first on the
  PATH. Arguments after `--` go to copilot.
- A failed setup never starts the orchestrator, because every tool call would be denied.
- `--skip-setup` reuses an earlier run's tools.

README step 6 uses it. RTK's hook stays as RTK writes it.

## Consequences
- The orchestrator's first tool call works on a machine with neither RTK nor `python` on the PATH, and its setup
  check passes without the operator installing the profile's SDK.
- Every kind of session now starts the same way: cloud, local worker, self-hosted runner, and the operator's
  orchestrator.
