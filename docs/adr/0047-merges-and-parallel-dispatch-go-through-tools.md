# ADR-0047: Merges and parallel dispatch go through tools

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-11-19
- Amends: ADR-0038 (stack refresh) and ADR-0040 (how verified work merges)
- Source: [agent-topology review](../reviews/agent-topology-review.md), finding 8; [plan](../reviews/agent-topology-plan.md),
  phase 3a

## Context
Three dispatcher rules lived only as prose in `agents/README.md` and both orchestration agents, and each
was broken at least once:
- **Stacked merges:** `merge-async` on a stacked PR merged the whole stack into `main`, unverified (pilot
  HR-04C).
- **Stack refresh:** a child PR that had already merged was merged with its base again (synthetic #123).
- **Parallel dispatch:** two tickets dispatched together owned the same file, or a new package shadowed a
  module of the same dotted name.

## Decision
1. **`tools/afs-merge`.**
   - `afs-merge work` merges a work PR into the default branch through the plain merge API. It refuses a
     draft, a stacked PR, a PR with open PRs stacked on it, any check not finished green, a workflow run
     waiting for approval, or a verified-merge check that isn't green. It never calls `merge-async`.
   - `afs-merge verifier` merges an audit Verifier's PR into the work branch it targets with
     `git merge --no-ff`, and refuses a PR that targets the default branch or a branch that isn't an open
     work PR's head.
2. **`stack_refresh.py`** leaves out merged and closed PRs even when the PR list names them, and refreshes
   stacks of any depth, parents first (now tested three deep).
3. **`tools/check_dispatch_paths.py`.**
   - It fails when two pieces of concurrent work (tickets from the plan, open PRs) own the same file, or a
     path creates a package where a module of the same dotted name exists, or the other way round.
   - Each session's own records don't count.
   - The dispatcher runs it before every parallel dispatch (`--tickets`), and the harness CI runs it on
     every PR against the other open PRs outside its own stack (`--pr`).
4. **The prose is retired.** `agents/README.md` and both orchestration agents cite the tools instead.

## Consequences
- The operator still decides every merge and approves every workflow run. The tool only refuses the
  unsafe ways, and it doesn't approve runs.
- A new CI job (`Concurrent work owns distinct files`) runs on agent PRs. It needs `gh` and the job's token.

## Amendment (M7, write slice): recordings and continuation PRs
`agents/README.md` dispatches two kinds of PR onto a work branch besides an audit Verifier's: the record
workflow's (ADR-0104) and a fix or continuation sub-issue's. Nothing merged them back. On the stand-in, #84 and
then #87 sat on the Characterizer's #83.
- `afs-merge recordings` merges an `afs/recordings-<run>` PR into the open branch it targets.
- `afs-merge continuation` merges a PR that closes a sub-issue of the ticket the work PR closes. It refuses a PR
  that closes the work ticket itself, because a stacked merge would close that ticket early (pilot HR-04A/B).
  It also refuses a PR that closes an unrelated issue, or none.

Both merge with `git merge --no-ff`, as `verifier` does.

## Amendment (M7, write slice): GitHub's native stacks
GitHub now has native stacked PRs, and its async merge API is the only one that merges a PR in a stack. After
the continuation PR (#87) stacked on #83 merged into it, GitHub still counted #83 as stacked. The synchronous
merge refused it: "Merging stacked PRs via this endpoint is not supported. Use the asynchronous merge endpoint
instead." (HTTP 403)

`afs-merge work` now falls back to `PUT …/merge-async` on exactly that refusal, with `merge_action:
direct_merge` and the head `sha` pinned. It polls `GET …/merge-async/{uuid}` until `merged`, and refuses on
`failed` or `enqueued`, or after 5 minutes.

This doesn't reopen pilot HR-04C. That endpoint merges every PR in the stack up to and including the one asked
for, but `work` reaches it only for a PR that targets the default branch (the stack's bottom) with no open PR
stacked on it, and every check green. So it merges exactly that PR.
- **Each check's latest run decides.** `checks_green` refused on any red run on the head. When the harness
  workflow is triggered again on the same commit (marking a PR ready, a stack refresh), the earlier runs are
  cancelled and re-run. #124 had three cancelled runs per check, each followed by green re-runs, and could never
  merge. Check runs are now reduced to the latest per app and name (by `started_at`, then id) before the
  pending and red tests, the way workflow runs already were for `action_required`. A later failure still
  refuses.
- **A continuation's sub-issue is closed by the merge tool.** GitHub's closing keywords fire only on the default
  branch, so after #121 and #124 merged into work branches, #120 and #123 stayed open. #86 had closed only
  through Copilot's own PR link. `afs-merge continuation` now closes each sub-issue the PR closes (completed,
  with a comment saying which work PR carries it to the default branch). The dry run says it will.
- **A code-changing Migrator ticket owns a test file, and a dispatched issue isn't dispatched again.**
  - BWC-102's approved plan gave it four production files and no test, so its mutation gate scored 0.000 and it
    couldn't write the tests that would kill its mutants. Neither the plan review nor the checks caught it.
    `check_plan.py` now refuses a builder ticket that changes code but owns no test file. Files the mutation gate
    leaves out, such as `Program.cs` and `__init__.py`, don't count as code.
  - Twice the orchestrator re-ran `afs-dispatch-cloud --issue 131` on an issue Copilot already had, and nothing
    started. It now refuses an issue assigned to Copilot, or closed by an open PR, and prints the sub-issue
    command, with `--base` set to that PR's head.
- **A spec can make tickets depend on each other.** BWC-103 (create) and BWC-104 (edit, delete) owned
  disjoint files, so the concurrent-work check passed and both ran at once. But BWC-104's spec cases create
  their book through `POST /api/books`, BWC-103's endpoint, so BWC-104 couldn't pass its spec and handed off.
  `check_plan.py` now reads the committed spec. A capability's `when` routes belong to the open builder that
  proves it. A builder whose spec setup (`given.requests`) uses another open builder's route, with no blocking
  edge between them, is an error naming the route. Generated ids, placeholders and numbers match any segment.

## Amendment (M7, BookCatalog write #180)
`afs-merge work` refused #180 only because it was a draft. Its Characterizer session handed off, and two
continuations finished the work and merged into its branch (`afs-merge continuation`). Nothing else would mark it
ready, and the orchestrator may not change another role's PR. Now a draft PR that has merged PRs on its branch is
marked ready (`gh pr ready`) and merged, once every check on its head is green. The tool says so. A draft with no
continuations merged into it is still refused.
