# ADR-0082: A session commits its own record, and its credits count once the bill agrees

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-18
- Source: operator design review, 2026-12-18 (the dashboard's sessions and their cost); extends ADR-0021, ADR-0080

## Context
The operator wants to see each finished session's cost and what it did, for cloud and local sessions alike.
Four things stood in the way:
- **No credits:** a cloud session's record (ADR-0021) holds output tokens only, flagged partial, so it can't be
  priced. The same Copilot log does carry a `session.usage_checkpoint` event with `totalNanoAiu` and
  `totalPremiumRequests`. GitHub doesn't document those fields.
- **No record from local sessions:** the cost hook writes the record at `sessionEnd`, after the agent has pushed.
  In the cloud, Copilot's final commit picks it up. Locally, nothing did.
- **Local PRs went unchecked:** a local session's PR (`local/<ticket>`, opened under the operator's account) wasn't
  recognised as an agent PR, so it skipped the return check altogether.
- **Missing records went unnoticed:** nothing failed when a session left no record.

## Decision
1. **The record says what the session ran and what it reported.** `afs-cost-hook` also keeps:
   - **`usage_checkpoint`:** the last checkpoint's `nano_aiu` and `premium_requests`, and `credits` = nano AIU /
     1e9, marked `verified: false`;
   - **`activity`:** one row per tool call (time, tool, and a short detail: a shell command's first 120
     characters or a file path), at most 300 rows, with `tool_counts`. Details are redacted: token shapes,
     `key=value` secrets, `Bearer …` and URL credentials become `***`. File contents are never copied.
2. **The session commits its own record.** The local session wrapper (`afs-worker _session`) commits only the
   new `.migration/costs/<session>.json` files to its branch as its last step, after the agent exits, and pushes
   them. This mirrors Copilot's final commit in the cloud. The worker, the local orchestrator, doesn't touch the
   branch.
3. **A PR without a record fails.**
   - `check_return_contract.py` treats `local/` branches as agent PRs.
   - An agent PR must add at least one session record. A PR without one came from a session that didn't finish
     its own work.
4. **Credits count once the bill agrees.**
   - `afs-costs verify`, run by the daily costs workflow after `fetch`, writes `billing/verdicts.json`, one verdict
     per billed day.
   - A day is verified when every session that day has a checkpoint, and their credits sum to within a tolerance
     (default ±10%) of the day's agent-SKU credits.
   - Until a day verifies, its sessions' credits show as unverified, next to their output tokens.
   - Usage outside the harness on the same account makes the sum fall short. Such a day stays unverified, and
     no verdict rounds a mismatch into a match.
5. **The append-only check covers session records only.** "Session records are append-only" now looks at
   top-level `.migration/costs/*.json` files only. The daily report and billing files under that folder are
   rewritten by the costs workflow; checking them made every costs PR fail.

## Consequences
- Local and cloud sessions leave the same evidence in their PRs, and a session that doesn't is caught by CI.
- The dashboard can show a finished session's credits, labelled unverified or verified, and what it ran.
- A verdict needs the billing data, so `BILLING_READ_TOKEN` must be set (operator checklist). Without it, credits
  stay unverified, honestly.
- If GitHub changes or documents the checkpoint fields, the verdicts show whether the reading still holds.

## Amendment (2026-12-19): Copilot's exit summary
A local session also records Copilot CLI's exit summary in its cost record as `copilot_summary`: AI credits,
duration and tokens (input, cached, written, output, reasoning), parsed from the last summary in the
session's log before the session commits its records. The CLI rounds what it shows (`1.7m`) and the format
isn't documented, so it is `verified: false` beside the hook's `usage_checkpoint`.

## Amendment (2026-12-20): local sessions' credits, cross-checks and dollars
Copilot CLI's local session log carries no `session.usage_checkpoint` events, so a local session's record has
no checkpoint. Its credits come from Copilot's exit summary (`copilot_summary.ai_credits`), which `afs-costs`
and the dashboard read when the checkpoint is missing, and they name the source. Where a session has both
figures, `afs-costs verify` cross-checks them: they agree within the tolerance, or within a cent for small
sessions. That is a check of the session's own figures, needing no billing token, and is weaker than a billed
day's verdict, which still alone makes credits `verified`. Dollars are shown at GitHub's rate of one cent a
credit.

## Amendment (M7, adopt#83): the finish-check record and continuations

- **Both hook records are committed.** A worker session commits its new `.migration/costs/<session>.json` and
  `.migration/evidence/finish-check/<session>.json`, and nothing else. Before this, only the cost record reached
  the PR, while a cloud agent's PR carries both. That matters because the PR check is to require both.
- **A continuation works on the ticket's own branch.** When the issue's `**Base branch:**` is the ticket's own
  branch (`local/<ticket>`), the session checks it out without creating it.
  - The branch's open PR is the session's PR, whatever its age.
  - Its base is what `AFS_BASE_REF` and the prompt name.
  - "Pushed" means the head moved since launch (`start_sha`).
  - A handoff counts only if this session's commits touched `.migration/handoffs/<ticket>.md`. Editing an
    earlier handoff file is updating the handoff, so it counts.
- **A session that never started is reported as one.** A `setup failed` outcome is handed off as *the session
  never started*, with no PR attempt or handoff check. Before this, an existing branch made such a session look
  pushed.
