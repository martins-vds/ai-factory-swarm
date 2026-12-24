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

## Amendment (M7, write slice): help probes and the quirk outbox
- **`--help` exits 0 for every tool.** An Analyst probed `afs-run --help`, got exit 2 (it printed a usage line),
  took it for a harness failure and stopped. `afs-run` and `align_domain.py` now answer `-h` and `--help` with
  exit 0. `tests/test_tools_help.py` runs `--help` on every Python tool in `tools/` (`afs-gh` is `gh`, so it's
  excluded).
- **A local session empties its own quirk outbox.** `afs-orchestrate` sets `AFS_ORCHESTRATED=1`. In such a
  session, `afs-preflight` runs `afs-quirk-open` before its checks whenever `.migration/quirks/*.md` exist. It
  then commits exactly the files that command changed. Without this, preflight refused the sub-agent's push
  while the draft existed, so the draft never reached the orchestrator that should open it. That happened on
  both of the stand-in's slices: by hand on #22, and stopped on #71. A local session signs in as the operator, so
  it's the same act the orchestrator would take. Cloud sessions still leave drafts in the PR for the
  orchestrator.
- **The stop rules are the contract's, and only the contract's.** Both of the write slice's later stops came
  from a rule the orchestrator added when it dispatched the Analyst: "Stop on harness failure and report exact
  errors." The Analyst took `afs-run --help`'s exit code, and then a schema error in a ledger file it had just
  written, for harness failures. `afs-migration-contract` now says that a check failing on the agent's own
  files is unfinished work to fix, defines a harness failure (a traceback, a tool contradicting its docs), and
  says a dispatcher's instructions add no stop rules. The orchestrator is told to add none. `afs-gh --help`
  outside a session describes the shim, so the help sweep covers every tool.
- **The orchestrator's session has the test services.** ADR-0106 left out the `services` step, on the grounds
  that "the orchestrator's roles don't run tests". But the agents it dispatches locally run in its session.
  The write slice's Analyst ran `afs-gates`: 14 tests failed with "ConnectionStrings__BookCatalog is required"
  and the spec host didn't start. The orchestrator then stopped before characterization, which needs the
  database too. `afs-orchestrate` now runs `services` like a local worker: the session's own compose project
  (`--isolate orchestrator`), reached through sockets (ADR-0087). It runs `afs-session-setup down` when the
  session ends, even if Copilot fails.
- **The harness's tools are on the session's PATH.** Skills call tools by name (`afs-where`, `afs-read`,
  `afs-graph-query`), but no setup step put `.migration/harness/tools` on the PATH. The orchestrator's shell
  said `afs-where: command not found` and fell back to the full path. `afs-session-setup`'s `tools` step,
  which cloud, local-worker and orchestrator sessions all run, now adds it. The tools are installed executable,
  and their `env python3` shebang resolves to the session's venv, which sits earlier on the PATH.
