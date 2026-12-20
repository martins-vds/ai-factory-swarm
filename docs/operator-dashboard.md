# Operator dashboard

Open the **Operator dashboard** canvas (`operator-dashboard`) in a Copilot session for this repository. It shows
two things (ADR-0083): what waits on you, and what your cloud and local agents are doing. The canvas only reads
and links. It can't approve runs, merge PRs, assign agents, cancel work or sign off on a slice.

The project extension advertises the canvas via `extension.json` and starts when it is opened. Its manifest uses
the compatible `version: 1` spelling supported by the Copilot CLI; the extension uses the runtime-provided
`@microsoft/copilot-sdk` and does not need a separate SDK installation.

On the machine running the extension, install Python 3 and sign in to `gh` with an account that can read the
pilot target, the synthetic target and the swarm repository. While the canvas is visible, the default schedule
refreshes sessions about every two minutes and Needs about every ten. Use **Refresh schedule** to choose manual
only or refresh both datasets every 1–1440 minutes, and **Refresh now** to request both immediately. The selected
schedule applies while the page is open; reopening it restores the default. The dashboard still checks its local
data every 15 seconds to show results and errors. Every GitHub request goes through the local generator using
`gh api`, so the browser never receives a token. If a refresh fails, the canvas keeps the last good data.

## What it shows

- **Needs your attention:** what only you can do, oldest first.
  - Workflow runs waiting for approval, one row per branch.
  - Ready pull requests to merge.
  - Slice acceptances waiting for the side-by-side check.
  - Tickets a local worker handed off (`afs:handoff`).
- **Sessions:** cloud and local together.
  - **Where** is `Cloud`, or the local worker's id. A ticket labelled `afs:worker:local` that no worker has claimed
    yet is listed as queued.
  - **Cloud sessions** keep their 60-minute limit (near limit, over limit, no PR).
  - **Local sessions** have no fixed limit (the worker's `session_minutes` may be unlimited). Their lease is
    their heartbeat: a lease past its expiry shows as `lease expired`.
  - **Finished sessions:** the last 7 days, with their outcome (finished, merged, delivered, handed off) and cost.
- **Last 24 hours:** a timeline with one lane per place sessions run (the cloud, each local worker). Sessions that
  overlap in a lane get their own track. Select a bar, or a row's **Details**, to open the session.
- **Session details:**
  - **What happened:** assignment or claim, lease, commits, PR opened, ready, merged, delivered or handed off.
  - **What it ran:** the tool calls from the session's record, such as shell commands and file paths, redacted at
    the source.
  - **Cost:** the session's credits, output tokens, premium requests and models.
- **Cost of finished sessions:** totals by day, agent, ticket or where.
  - Credits come from each session's own record (ADR-0082) and are labelled **unverified**, until the target's
    daily check (`afs-costs verify`) matches that day against GitHub's billing report.
  - A finished session without a record is counted as "without credits", never estimated.

Cost and tool activity exist only for finished sessions: a session commits its record as its last step.

## Generating snapshots

`tools/afs-dashboard needs` and `tools/afs-dashboard sessions` take one `--repo OWNER/REPO` per repository and
`--out`. Use `.afs-dashboard/needs.json` or `.afs-dashboard/sessions.json` as local fallback snapshots;
`.afs-dashboard/` is ignored by Git. **Generator & input** shows the command, the source and when it was generated.
Sessions go stale after five minutes, Needs after an hour.

**How sessions are found:**
- **Cloud sessions:** open Copilot-linked `[WIP]` PRs, and assigned issues without a PR. A session has finished
  when its PR's title changes out of `[WIP]`, or the PR closes without `[WIP]`.
- **Local sessions:** these come from the labels the worker keeps (ADR-0080, ADR-0081). The `afs:claimed` label's
  time is the start. The lease label names the worker and its expiry. `afs:delivered` or `afs:handoff` marks the
  end. The session's PR is the one on `local/<ticket>`.

`tools/afs-dashboard trend` and `health` still generate the eval-trend and test-health tables for other uses. The
canvas no longer shows them.

## Executable acceptance spec

The [Gherkin features](../tests/dashboard-bdd/features/) are the dashboard's acceptance contract. Cucumber runs them
against the real `afs-dashboard` CLI and canvas in Chromium. A local `gh` double serves GitHub REST fixtures and
rejects writes, so the scenarios need no GitHub credentials or network calls. The **Operator dashboard acceptance**
job runs the same suite on pull requests.

```bash
python3 -m pip install pyyaml
cd tests/dashboard-bdd
npm ci
npx --no-install playwright install --only-shell chromium   # or DASHBOARD_CHROME=/path/to/chrome npm test
npm test
```
