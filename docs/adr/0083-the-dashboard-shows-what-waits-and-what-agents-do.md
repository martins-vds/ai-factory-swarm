# ADR-0083: The dashboard shows what waits on the operator and what the agents do

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-18
- Source: operator design review, 2026-12-18 ("I'm really only interested in what's waiting for me to approve and
  the sessions running, as a cloud agent or a local agent"); builds on ADR-0080, ADR-0081, ADR-0082

## Context
The operator dashboard canvas showed Needs and remote sessions, and also the eval trend, case results, role coverage
and test health. Those last four came from the agent-folding and eval work, and the operator no longer uses them
day to day. The sessions view knew only cloud sessions, and it showed neither what a session did nor what it
cost. Local workers (ADR-0080) and session records with usage and activity (ADR-0082) now make both possible.

## Decision
1. **Two subjects only.** The canvas shows **Needs your attention** and **Sessions**, with a timeline, a session's
   details and cost totals. The eval trend, case results, coverage and test-health sections are removed from the
   canvas; their generator commands remain for other uses. The eval repository is no longer in the default set.
2. **Needs** also lists tickets a local worker handed off (`afs:handoff`). Waiting time reads in hours under a day.
3. **Cloud and local sessions in one list,** with **Where**: `Cloud` or the worker's id.
   - **Local sessions come from GitHub.** The worker's own labels are the record (ADR-0080): claim time, the lease
     (worker and expiry), delivered or handed off, and the `local/<ticket>` PR. So the dashboard runs on any
     machine and assumes nothing about where the worker is.
   - **States:** `queued` (labelled, not claimed), `running`, `lease expired` (the lease is the heartbeat), `lease
     lapsed`, `delivered`, `handed off`.
   - **No 60-minute rule for local sessions:** a local session's limit is the worker's own and may be unlimited.
4. **Events, activity and cost per session.**
   - **Events** come from the issue's and PR's timelines and the PR's commits.
   - **Activity and cost** exist only for finished sessions. They come from the session records the PR adds
     (ADR-0082), so nothing is estimated while a session runs.
5. **Credits are labelled, never guessed.**
   - A session's credits show as **unverified** until the target's `billing/verdicts.json` verifies its day.
   - A session without a record, or without a usage checkpoint, counts as "without credits".
   - The totals keep verified, unverified and unpriced apart.
6. **Still read-only.** There are no buttons or forms, and every link points to GitHub or to the page itself
   (selection is a URL fragment). The local server answers GET only.

## Consequences
- One place to see what waits, and every session wherever it runs, with what it did and what it cost.
- The dashboard needs nothing from the worker beyond the labels it already keeps, plus the session record each
  session commits.
- Cost history covers 7 days of finished sessions. Longer history stays with `afs-costs report`.
- Removing the eval sections shrinks the acceptance suite to what the canvas shows.
