# ADR-0095: One graph build for CI and local sessions

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-20
- Source: the synthetic LI-04 local run; the operator's decision that Understand Anything and Graphify run locally
  too; amends ADR-0009, ADR-0025 and ADR-0035

## Context
The code graph was built only by the afs-understand workflow. Its steps were a block of shell in the workflow
file:
1. copy what is analysed;
2. run Understand Anything;
3. run Graphify;
4. run the enrichers;
5. stamp the graph.

Nothing else could run them. LI-04's Planner was asked to check its slice fix against the target graph. It found
no command to build one, and handed in its fix unchecked. Session setup fetched Understand Anything but not
Graphify. LI-03 had the same gap: its unowned routes showed up only at acceptance.

## Decision
- **`tools/afs-understand`** holds the build steps. The workflow calls it with `--out .migration/graphs/<side>/<scope>`,
  this run's identity and its URL. A local or cloud agent session calls the same command.
- **Two depths:**
  - `--deterministic` runs Graphify and the profile's enrichers only. It needs no LLM and no token, and takes
    seconds.
  - Without it, Understand Anything runs first through the Copilot SDK, as in CI. That costs AI credits and needs
    a token.
- **`--working-tree`** (target only) analyses the files as they are now, committed or not. The graph records
  `tree.<path>: working-tree`, so the freshness check can never take it as fresh.
- **`--gate`** runs the graph gate on the graph it built. For the target, ownership is enforced as at acceptance.
  `graph_gate.py --graph DIR` gates any graph folder.
- **Local output** goes to `.afs-graphs/<side>/<scope>`, which the tool adds to `.git/info/exclude`. A local graph
  is for an agent's own checking. Acceptance still builds the graph it judges in CI, for the exact commit
  (ADR-0035).
- **Session setup** gains a `graphify` step:
  - the hash-pinned lock in its own Python 3.12 venv, as the workflow installs it;
  - it exports `AFS_GRAPHIFY`;
  - local worker sessions and cloud agent sessions both run it.

  The `understand` step also installs the pinned Copilot SDK (`copilot_sdk` in session-setup.json) and exports
  `AFS_UNDERSTAND_PYTHON`.
- **ARM:** the Graphify lock carries the aarch64 wheel hash next to the x86_64 one for every compiled package,
  so it installs on Windows on ARM.

## Consequences
- A Migrator, Planner or Auditor can check routes, data paths and ownership before handing in work. Their
  agent files say how.
- The workflow and local sessions can't drift apart: there is one build.
- Locally, the full build needs no token. With `GITHUB_TOKEN` unset, the Copilot SDK signs in as the user the
  Copilot CLI is signed in as. Verified on WSL ARM on 2026-12-20: about 5.6 AI credits for a one-line prompt.
  - The SDK runs its own runtime. Pointing it at the installed CLI fails on a protocol version mismatch, so
    `COPILOT_CLI_PATH` stays unset.
  - Untested inside Copilot's sandbox, which hides the home folder where the sign-in lives.
