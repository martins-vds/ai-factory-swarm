# ADR-0080: Local workers pull labelled tickets into Docker sandboxes

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-18
- Source: operator design review, 2026-12-18 (local agents on WSL); ADR-0008, ADR-0021, ADR-0034

## Context
Every ticket so far ran on a cloud agent: the dispatcher assigns Copilot to the issue, and GitHub runs the
session. The operator also wants agents running on their own machine (for example WSL) to work on tickets. The
harness already points that way: plans can mark a ticket `worker: local`, the profile has
`concurrency.remote_workers`, and ADR-0034 notes the stop hook also runs in the CLI. But nothing lets a local
machine find a ticket, claim it, run it and deliver it without someone driving each step.

Constraints from the operator:
- **No inbound path and no runner.** The machine can't register a self-hosted Actions runner or accept
  webhooks, so it must poll, over outbound HTTPS only.
- **No assumption about where the target lives.** No fixed checkout path, no target CI triggering the work.
  The worker learns everything it needs from the tracker. GitHub comes first; other trackers come later
  behind the same interface.
- **Labels, not comments,** record the claim and its lease.
- **Docker Sandboxes** isolate each session: one microVM per session, with only the workspace mounted.
- **At most 3 sessions at once** on one machine.

## Decision
1. **The ticket declares where it runs.** The dispatcher publishes a local ticket exactly like a cloud one
   (Files list, epic, return file). Instead of assigning Copilot, it adds the label `afs:worker:local`. The
   plan's `worker: local` field decides which. Nothing else about the ticket changes.
2. **`afs-worker` polls.** `afs-worker` is a harness tool, also usable on its own. It reads its targets
   (`owner/repo` list), its worker id and its limits from a config file in the worker's home, never from a
   checkout. Every `interval` seconds (default 60) it lists the open issues labelled `afs:worker:local`
   without `afs:claimed`, `afs:delivered` or `afs:handoff`, oldest first. It starts sessions up to
   `max_parallel`. That is the target profile's `concurrency.max_parallel_workers` (set to 3 on the
   synthetic target), capped by the worker's own setting.
3. **The claim and lease are labels.**
   - **Claiming:** one call adds `afs:claimed` and `afs:lease:<worker-id>:<expiry>`. The worker id is at most
     20 characters (`[a-z0-9-]`). `<expiry>` is UTC `YYYYMMDDTHHMMZ`. The name stays within GitHub's
     50-character label limit.
   - **Resolving a race:** the worker then reads the issue's timeline. Among the `afs:lease:*` labels still
     on the issue, the earliest `labeled` event wins; ties go to the lower worker id. A loser removes its own
     lease label and moves on.
   - **Renewing:** while a session runs, the worker renews the lease every third of its length (default
     lease 30 minutes). It adds the new lease label before removing the old, so the issue never shows no
     lease.
   - **Expiry:** a lease past its expiry is dead. Any worker may remove it, and `afs:claimed` with it when no
     lease is left. The ticket is then free again.
   - **Cleanup:** a lease label is deleted from the repository when it is removed, so leases don't pile up as
     repository labels.
4. **Each session works in its own clean workspace.** The worker clones the target from the clone URL the
   tracker reports into a new per-ticket directory under its own work root. It checks out the ticket's base
   branch and creates `local/<ticket>`. It never touches any other checkout.
5. **The session runs in a Docker sandbox, as the cloud agent would.**
   - **Isolation:** `sbx` starts the agent CLI (default Copilot CLI, which shares the cloud agent's custom
     agents and hook format) in its own microVM, with only the workspace mounted.
   - **Prompt and role:** the issue body is the prompt; the role is the same `.github/agents/afs-*.agent.md`.
   - **Hooks:** the target's `.github/hooks` run inside the session, so `afs-finish-check` (ADR-0034) and the
     cost hook (ADR-0021) apply locally as they do in the cloud.
   - **Credentials:** the model credential lives in the `sbx` secret store. The sandbox gets **no** token
     that can push or write to the tracker.
6. **The worker, not the agent, delivers.** When the session ends, the worker:
   - pushes `local/<ticket>` from the host;
   - opens a PR that names the issue;
   - swaps `afs:claimed` and its lease for `afs:delivered`.

   A session that ends in a handoff is delivered the same way, labelled `afs:handoff` instead. Re-dispatching
   is the operator's or orchestrator's call (ADR-0008): they remove the label. A session that exceeds its
   time limit is stopped, and its lease lapses. CI on the PR stays the authority, exactly as for cloud work.
7. **Provenance.** The PR body names the worker id, and the run journal records `worker: local:<worker-id>`.
   Evidence then shows where each ticket ran.
8. **One tracker interface.** The worker talks to a target only through git (clone, push) and a small tracker
   adapter: list labelled issues, add or remove labels, read the timeline, open a PR. GitHub is the first
   adapter; another tracker needs only those calls.

## Consequences
- A ticket runs locally or in the cloud by a label. The return, gates, hooks and CI are the same either way.
- Identity: for now the worker runs under the operator's account, so its PRs are authored by the operator and
  need another approver (ADR-0031). A separate machine identity (bot account or GitHub App) would let the
  operator approve local work. It's deferred, not rejected.
- Labels are visible and cheap, but GitHub gives no compare-and-swap. The timeline rule in 3 makes a race
  resolve the same way for every worker. A partition can still let two sessions run briefly; the loser's work
  is discarded when it sees it lost on its next renewal.
- Polling adds up to `interval` seconds of latency and uses API quota. At the default interval, three targets
  stay well inside GitHub's rate limit.
- Proven by drills before use: two workers racing for one ticket, a lease expiring after a killed worker, a
  missing return fixed by the stop hook inside the sandbox, a handoff delivered and labelled. Then one
  synthetic ticket runs end to end on the operator's WSL machine.
