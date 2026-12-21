# ADR-0099: Self-hosted runners work labelled tickets

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-20
- Source: the operator; builds on ADR-0080 (local workers) and ADR-0084, ADR-0098 (the AFS GitHub App)

## Context
Tickets run in two places today:
- **the Copilot coding agent,** on GitHub's runners;
- **a local worker** (ADR-0080), a loop on the operator's machine that claims issues labelled `afs:worker:local`.

The operator wants a third place: a self-hosted GitHub Actions runner, started when an issue gets a label. It
should behave like the cloud agent where it can (a ticket in, a PR out, a pinned toolchain), keeping what the
local worker's runs taught us:
- leases and handoffs;
- the finish check and preflight;
- stopping what a stopped session leaves behind;
- cost records that always land.

## Decision
- **Trigger.** Labelling an issue `afs:worker:self-hosted` starts the AFS self-hosted session workflow on a
  runner labelled `afs-self-hosted`. Running the workflow by hand with an issue number starts it again.
- **Engine.** The job runs the worker pinned in the target (`.migration/harness/tools/afs-worker`, which bootstrap
  now installs) as `once --label afs:worker:self-hosted --issue <n>`. It's the same code as the local worker:
  - lease labels, a session from `afs-session-setup`, the finish check, the PR, and the handoff or delivery
    comment;
  - the stop that also ends a session's escaped processes, by its session token;
  - the cost record pushed to `afs/costs/<session>`.

  The worker learns two options for this: `--label`, which ticket label it works, and `--issue`, one issue only.
- **Toolchain.** As the cloud agent's: Python, Node, uv, and Copilot CLI at the version copilot-setup-steps pins.
  Everything is installed under the job's temporary folder, because a self-hosted runner's machine is shared
  between jobs. git and gh get a job-local configuration (`GIT_CONFIG_GLOBAL`).
- **Credentials.**
  - **GitHub** (claim, labels, clone, push, PR): a token from the AFS GitHub App, then secret `AFS_WORKER_TOKEN`,
    then the workflow's own token. The own token warns, because its pushes start no CI on the session's PR.
  - **Copilot:** `COPILOT_GITHUB_TOKEN`, from a secret of that name or from the runner's own
    `COPILOT_GITHUB_TOKEN`, `GH_TOKEN` or `GITHUB_TOKEN`. Without one, the runner user's own Copilot CLI sign-in.
    A classic personal token (`ghp_`) is refused, since Copilot CLI doesn't accept one.
  - **Kept apart:** the GitHub token reaches `gh` (and git, through `gh`) through a job-local `GH_CONFIG_DIR`,
    never through `GH_TOKEN`. Copilot reads `GH_TOKEN` before its own sign-in, and an app token can't use Copilot.
- **Sandbox:** `none`. The runner's machine is the boundary, as a cloud runner is for the coding agent.
- **Comments.** The worker now comments on delivery too, naming the PR, not only on a handoff. A job's comment
  points at the job's log rather than a machine.

## Consequences
- An operator with a runner can move a ticket from the cloud agent or a local worker to the runner by changing
  one label.
- The runner needs `gh`, and `docker` for tickets whose profile declares test services. The job checks for both.
- Each job works one issue. Parallelism comes from more runners; the leases keep two jobs off the same ticket.

## Amendment: the pinned Copilot CLI is the one that runs

The runner drills found the job installing Copilot CLI 1.0.105 and running 1.0.129: the CLI hands off to the
newest build in the runner user's `~/.cache/copilot/pkg`, which the operator's own Copilot use fills. The job sets
`COPILOT_AUTO_UPDATE=false` for every step, so sessions inherit it, and the install step fails unless
`copilot --version` names the pinned version.

## Amendment: a run started by hand works its issue, or fails saying why

DR-09: the workflow started by hand for an issue without the `afs:worker:self-hosted` label found no candidate
and ended green, having done nothing. A run started by hand now labels the issue first, with the workflow's own
token, whose events start no second job. And `afs-worker once --issue N` exits 1 with the reason when it starts
nothing: closed, without the label, already delivered, handed off or claimed, or no declared ticket.

## Amendment: a cancelled job hands its session off

DR-10: cancelling the job let the runner kill every process it started, so nothing was left running, but the worker
wrote nothing. The ticket stayed `afs:claimed` with a live lease, and the stopped session's cost was never
recorded. The step now `exec`s the worker, so the runner's SIGINT reaches it rather than a shell waiting on it. A
runner job's `once --issue` turns SIGINT or SIGTERM into a handoff: it stops the session, records its cost on its
`afs/costs/<session>` branch, releases the lease and claim, and comments "the runner's job was cancelled". A step
`if: cancelled()` runs `afs-worker abort` before the runner's process sweep, in case the worker was killed first.
A local `once` keeps the default signal handling.

The DR-09 retest found the label listing lagging a label added seconds before, so a runner job (`--issue`) now
reads its one issue directly and checks its label there.
