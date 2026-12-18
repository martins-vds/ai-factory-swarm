# ADR-0080: Local workers pull labelled tickets into sandboxed sessions

- Status: Accepted; the session lifecycle (decisions 5 and 6) is amended by ADR-0081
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
- **Each session is sandboxed.** The operator prefers Copilot CLI's built-in local sandbox, which needs no
  extra install, and whose credential proxy lets the agent push and open its PR without seeing the token. Docker Sandboxes (`sbx`, one microVM per session) are the stronger alternative.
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
5. **The session runs sandboxed, as the cloud agent would.**
   - **Agent and role:** the worker starts the agent CLI (default Copilot CLI, which shares the cloud agent's
     custom agents and hook format) in the workspace. The issue body is the prompt; the role is the same
     `.github/agents/afs-*.agent.md`.
   - **Hooks:** the target's `.github/hooks` run, so `afs-finish-check` (ADR-0034) and the cost hook (ADR-0021)
     apply locally as they do in the cloud.
   - **Isolation backend (`sandbox`), one of two:**
     - **`copilot` (default):** Copilot CLI's own local sandbox, run through Microsoft's MXC. On Linux and WSL it
       uses bubblewrap 0.5 or later, plus slirp4netns, `unshare`/`nsenter` 2.35+, iptables and `/dev/net/tun`
       for outbound traffic.
       - **Invocation:** each session runs headless with the workspace as its working directory, using only
         options in GitHub's Copilot CLI command reference: `copilot --sandbox --agent=<role> --allow-all-tools
         --no-ask-user --log-dir=<session logs> -p "<issue body>"`. `--sandbox` turns the sandbox on for that
         session whatever the saved setting; `--allow-all-tools` is required for non-interactive runs and is
         acceptable only because the sandbox bounds it; `--no-ask-user` stops the agent pausing for input nobody
         will give. `<role>` must be one of the target's `.github/agents/<role>.agent.md`, or the session hands
         off without running. Copilot CLI prefers a user-level agent (`~/.copilot/agents`) over a repository's
         with the same id, so the worker refuses to start while any `afs-*` agent is there.
       - **Fail closed:** before claiming anything, the worker checks that `bwrap` (0.5+) and `slirp4netns` are
         present and refuses to start without them. (Correction: an earlier draft had the worker set
         `sandbox.failIfUnavailable`. GitHub documents that key only as an enterprise-managed setting, so the
         worker doesn't rely on it; the preflight is the check.)
       - **Scope:** the sandbox's defaults already fit: writable working directory, temp folders, caches and git
         metadata; the rest of the repo above it read-only; **no home directory**; outbound internet on, local
         network off.
       - **Credentials:** the sandbox's credential proxy stays on (its defaults). Sandboxed git gets placeholder
         credentials, and the proxy supplies the real ones only for the original host and repository path.
         `gh` gets a placeholder `GH_TOKEN`, and the real token goes only to `github.com`, `api.github.com` and
         `uploads.github.com`. The agent can push and open its PR but never sees the token. Outbound connections
         stay allowed; any allow-list must include `github.com` and `api.github.com`.
       - **No bypass:** the operator turns off "Allow sandbox bypass" once in `/sandbox config` (bypass requests
         are on by default, and an approved bypass skips credential masking). With nobody to approve, a blocked
         command must fail, not wait to run outside the sandbox.
     - **`sbx`:** a Docker Sandboxes microVM with only the workspace mounted, and the model credential in the
       `sbx` secret store. It's for hosts where the stronger wall is wanted and `sbx` can be installed.
   - **Credentials with `sbx`:** git and `gh` credentials come from the `sbx` secret store, under the same rule:
     the agent can use them but never sees them.
6. **The agent delivers its work; the worker owns the labels and checks.** As in the cloud, the agent pushes
   `local/<ticket>` and opens a PR naming the issue, through the sandbox's credential proxy. When the session ends,
   the worker:
   - **checks the labels:** the lease labels are only the ones the worker set. An agent that touched them, or any
     other worker's, fails the ticket into `afs:handoff`, with the reason;
   - **checks the PR:** exactly one PR came from this session, for this ticket's branch;
   - **falls back:** if the session pushed a branch but opened no PR, it opens the PR itself so the ticket is
     still delivered;
   - **relabels:** it swaps `afs:claimed` and its lease for `afs:delivered`, or for `afs:handoff` when the session
     ended in a handoff.

   Re-dispatching is the operator's or orchestrator's call (ADR-0008): they remove the label. A session that
   exceeds its time limit is stopped, and its lease lapses (amended by ADR-0081: it is handed off). CI on the PR stays the authority, exactly as for cloud
   work.
7. **Provenance.** The PR body names the worker id, and the run journal records `worker: local:<worker-id>`.
   Evidence then shows where each ticket ran.
8. **One tracker interface.** The worker talks to a target only through git (clone, push) and a small tracker
   adapter: list labelled issues, add or remove labels, read the timeline, open a PR. GitHub is the first
   adapter; another tracker needs only those calls.

**Distribution.** The worker ships as a release archive, not as a harness checkout: a tag `afs-worker-vX.Y.Z`
publishes `afs-worker-X.Y.Z.tar.gz` and its SHA-256 (`tools/package_worker.py`, reproducible). A worker machine
installs it with the bundled `afs-worker.sh`, which runs the worker in its own uv virtual environment with a
pinned Python (3.12, as CI), so the machine's own Python doesn't matter. `afs-worker update` downloads a
release, verifies its checksum and switches to it. Setup and running: `docs/local-workers.md`.

## Consequences
- A ticket runs locally or in the cloud by a label. The return, gates, hooks and CI are the same either way.
- Identity: for now the worker runs under the operator's account, so its PRs are authored by the operator and
  need another approver (ADR-0031). Through the proxy, the agent's `gh` calls carry the operator's full access,
  not only the target repo's; git is pinned to the target repository. The worker's label and PR checks catch
  misuse after the fact. A fine-grained token limited to the target repository narrows it with no design
  change. A separate machine identity (bot account or GitHub App) would let the
  operator approve local work. It's deferred, not rejected.
- Labels are visible and cheap, but GitHub gives no compare-and-swap. The timeline rule in 3 makes a race
  resolve the same way for every worker. A partition can still let two sessions run briefly; the loser's work
  is discarded when it sees it lost on its next renewal.
- Polling adds up to `interval` seconds of latency and uses API quota. At the default interval, three targets
  stay well inside GitHub's rate limit.
- The `copilot` backend is a lighter wall than a microVM. Copilot's own file tools run inside the CLI process
  and check the sandbox policy only on a best-effort basis, so the backstop is the fail-closed setting, no push
  credential in the session, and CI on the PR. Hosts that need more use `sbx`.
- An unknown to settle first, by drill: GitHub's docs don't mention WSL. Headless runs are documented
  (`copilot --sandbox -p`).
- Proven by drills before use: the `copilot` sandbox starting headless on WSL, and failing closed when
  bubblewrap is missing; two workers racing for one ticket, a lease expiring after a killed worker, a
  missing return fixed by the stop hook inside the sandbox, a handoff delivered and labelled. Then one
  synthetic ticket runs end to end on the operator's WSL machine.
