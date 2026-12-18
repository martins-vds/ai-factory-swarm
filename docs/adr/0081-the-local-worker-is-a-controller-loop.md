# ADR-0081: The local worker is a controller loop

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-18
- Source: operator design review, 2026-12-18 ("a controller loop like Kubernetes, constantly checking the desired
  vs actual state"); amends ADR-0080 decisions 5 and 6 (the session lifecycle)

## Context
ADR-0080's first worker ran each session as a thread. The thread was a blocking child process plus a renewer
thread, so every session lived and died with the worker process:
- **Restart:** stopping or upgrading the worker killed every running session, losing up to `session_minutes` of
  work.
- **Crash:** a worker that died on its own could leave sessions running unsupervised. Their leases lapsed, so
  another worker could claim the ticket while the first session was still pushing.
- **Timeout:** this killed only the `copilot` process, not its process tree.
- **Restart knowledge:** a restarted worker didn't know what had been running, or how it ended.

Spawn-and-forget is no answer. By design the agent never touches labels, so someone must renew the lease, check
the result and relabel the issue. The question is how the worker supervises robustly.

## Decision
1. **A controller loop with desired and actual state.**
   - **Desired state:** the tracker's labels. Which tickets are open and labelled `afs:worker:local`, and which carry
     this worker's lease.
   - **Actual state:** one session record per held ticket, plus the live process groups. Records are JSON files
     under `<config dir>/sessions/`.
   - **Level-triggered passes:** every `interval` seconds, one pass observes both and acts on every difference.
     Nothing depends on catching an event. A pass that crashes halfway, or a failure on one record, is completed by
     a later pass. Every step is idempotent.
2. **Write-ahead records.** The worker writes the record before each step it takes: claimed, then launched with
   what will run, then running with its process. Whatever point the worker dies at, the record says how to carry
   on.
3. **Sessions are their own process groups and outlive the worker.** The worker starts
   `afs-worker _session <record>` in a new session (`setsid`). That process does the following:
   - clones and branches;
   - checks the role is one of the target's agents;
   - runs the agent;
   - writes `result.json`.

   It also writes `started.json` (its pid and start time) first. A session is identified by pid **and**
   process start time, so a reused pid is never mistaken for it.
4. **Reconciling one record**, in order:

   | Observed | Action |
   |---|---|
   | Issue closed, or `afs:worker:local` removed | Desired state is "no session": stop the process group, release the lease and claim, forget the record. This is a **cancel**, not a handoff: removing the label is the operator's kill switch. |
   | Our lease label gone | Stop the session; `afs:handoff` with the reason. |
   | Claimed but not launched | Adopt it if `started.json` names a live process (the worker died between launching and recording). Otherwise launch. |
   | Running, past its deadline (if it has one: `session_minutes: unlimited` gives none) | Stop the whole process group (TERM, then KILL after a grace period); `afs:handoff`. This **changes ADR-0080**, where the lease lapsed and the ticket could be retried forever. A ticket that runs out of time is now a human's call. |
   | Running | Renew the lease when two-thirds of it remains, add-before-remove (ADR-0080). |
   | Ended with `result.json` | ADR-0080's delivery checks: lease intact, exactly one PR, the worker opens the PR if the agent only pushed, the handoff file. Then relabel and forget the record. |
   | Ended without a result | The session was killed, or the machine restarted. `afs:handoff`, reason "lost". |

5. **Orphan leases are released.** A lease of this worker's with no record (the worker died between claiming and
   recording) is removed, so the ticket is free again.
6. **Admission comes last in a pass.** After reconciling, the pass claims new tickets up to `max_parallel` and the
   target's `concurrency.max_parallel_workers` (ADR-0080's claim rule is unchanged).
7. **Operator controls:**
   - **`stop`:** stops only the loop. Sessions keep running, and a `start` within `lease_minutes` adopts them, so
     an upgrade loses no work.
   - **`stop --session <ticket|owner/repo#n|#n>` (`abort <session>`):** stops one session's process tree and hands
     its ticket off; the loop and the other sessions carry on. Removing the issue's `afs:worker:local` label is the
     remote equivalent, as a cancel.
   - **`stop --sessions` (`abort`):** stops every session and hands its ticket off.
   - **Locking:** the loop and these commands hold a per-record lock while acting, and re-read the record under
     it, so they never act on one session at once.
   - **`drain`:** claims nothing new, and the loop exits once its sessions end.
   - **`status`:** lists the sessions held.

## Consequences
- **Restarts and upgrades:** restarting or upgrading the worker no longer loses running work. `update` stops the
  loop, installs and restarts, and the sessions carry on.
- **No duplicate work:** two workers never work one ticket through a lapsed lease. If our lease is gone, the
  session is stopped. A worker down longer than `lease_minutes` finds its lease reaped and stops its session
  instead of racing the new holder.
- **Timeouts:** these end the whole process tree.
- **Simpler worker:** one single-threaded loop with no threads. It is tested deterministically against an
  in-memory tracker and process table, plus real-process tests for process groups and the session launcher.
- **Unlimited sessions:** a local machine can let a session run as long as it needs, with
  `session_minutes: unlimited`. Its lease is renewed throughout. A session stuck without exiting then holds its
  ticket until the operator removes the label or runs `stop --sessions`.
- **Not detected:** a session that hangs without exiting is caught only by its deadline, when it has one. A stall rule ("no log output
  for N minutes") can come later if hangs show up in practice.
- **No mid-session steering:** `copilot -p` runs to completion. A handed-off ticket gets a fresh session, not a
  resumed one, as in the cloud.
