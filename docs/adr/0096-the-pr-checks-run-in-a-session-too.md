# ADR-0096: The PR's checks run in a session too

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-20
- Source: the operator's review of what runs only in CI, after ADR-0095; amends ADR-0034 and ADR-0085

## Context
Two parts of the afs-harness-check workflow lived only in the workflow file:
- **The PR gates.** Build, idiom, tests, spec, CRAP and mutation on changed code ran in a Python block inside the
  workflow, followed by the coupling guard. Sessions ran gates one by one under names they chose. The finish
  check then had to guess which run was which gate; #292 fixed a false "stale gate" finding that came from this.
- **Three harness checks** were shell in the workflow: session records are append-only, no unopened quirk drafts,
  and the RTK block. The other harness checks are tools, but nothing ran them together outside CI. So a session
  learned about a broken return contract, a stale graph or an unowned route only after it pushed.

## Decision
- **`afs-gates`** runs the profile's PR gates through afs-run under CI's run names (`<gate>-<i>`), then the
  coupling guard as `test-health`. The gates job calls it with `--ticket ci`; a session calls it with its ticket.
  `AFS_BASE` (what mutation on changed code and the coupling guard diff against) defaults to the session's PR
  base.
- **`check_pr_hygiene.py`** holds the three shell checks. The RTK check runs `rtk init --copilot` in a scratch
  copy, never in the checkout.
- **`afs-preflight`** runs, in CI's order and with CI's arguments, every harness-check tool that needs only the
  checkout (`gh` for a few). A test keeps it in step with the workflow: every tool the workflow calls is either a
  preflight check or listed as CI-only with its reason. The CI-only ones need the PR itself or other state:
  - the stacked-base check reads the PR event;
  - concurrent-work paths compare against the other open PRs;
  - gap-issue closing writes to issues;
  - ticket reconciliation works on issues and PRs as if merged.
- **The local worker** gives each session `AFS_BASE_REF` (`origin/<PR base>`), `AFS_TICKET` and `AFS_ROLE`.
  Where `AFS_BASE_REF` is set, the finish check runs afs-preflight and reports each failing check as a mechanical
  finding.
- **Cloud setup stays as it is.** copilot-setup-steps still checks out the source with `actions/checkout` and
  installs RTK and Python inline, because:
  - a private source needs `SOURCE_READ_TOKEN`, which `afs-session-setup source` doesn't use;
  - the step runs before the harness is installed (SY-01);
  - the runner has no `uv`, which the session-setup Python step needs.

  The steps after those already go through afs-session-setup (ADR-0085).

## Consequences
- A session's gate results carry CI's names, and a session sees CI's harness failures before it pushes.
- A check added to the workflow without a place in afs-preflight fails the harness's own tests.
- Cloud sessions don't get `AFS_BASE_REF`, so their finish check doesn't run afs-preflight. CI still runs every
  check on their PRs.
