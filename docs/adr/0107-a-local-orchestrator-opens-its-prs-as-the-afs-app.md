# ADR-0107: A local orchestrator opens its PRs as the AFS GitHub App

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-23
- Source: M7 (#329), the .NET stand-in's acceptance PR; builds on ADR-0031 (sign-off is an approver's review),
  ADR-0084 (the AFS GitHub App), ADR-0098 (workflow PRs open with the App's token), ADR-0106 (afs-orchestrate)

## Context
A slice's sign-off is an approving review on its acceptance PR by a login in the profile's `signoff.approvers`
(check_signoff.py). The operator runs the Program Orchestrator locally under their own `gh` login (ADR-0106), so
the PRs it opens, the acceptance PR among them, are authored by the operator. GitHub refuses an approving review
from a PR's author. When the operator is the approver, as on a one-person target, the stand-in's acceptance PR
could never be signed off: every check passed except the sign-off, and nothing the operator could do would
satisfy it short of a second person or a work-around.

The same arrangement left a gap ADR-0031 names as residual risk: a session holding the approver's own login.
The PR's author and its approver should be different identities by construction.

## Decision
- **`afs-gh`** is the `gh` a local orchestrator session runs. `gh pr create` runs with an installation token from
  the AFS GitHub App (`afs_app_token.py`: an RS256 JWT signed with `openssl`, exchanged for a token for the
  clone's repository, cached git-excluded in `.afs-local` until near expiry). Everything else, issues, assigning
  the Copilot coding agent (which needs a person's token), merges and API calls, runs as the operator, unchanged.
- **`afs-orchestrate`** puts `afs-gh` first on the session's PATH as `gh` when `AFS_APP_CLIENT_ID` and
  `AFS_APP_PRIVATE_KEY_FILE` are set. Without them it warns that the session's PRs will be the operator's and
  that the operator can't approve them.
- `afs-gh` refuses `gh pr create` without the App rather than falling back to the operator's login, so the wrong
  author doesn't happen quietly.
- The private key is the operator's own file, which they place and name. Nothing in the harness asks for it,
  copies it or stores it.

## Consequences
- The operator approves the orchestrator's PRs as a reviewer, and check_signoff's approval can be given.
- The App needs Pull requests: Read and write, which it already has (ADR-0084).
- A local session needs the App's private key on the operator's machine, as well as in the target's secrets.
- Pushes still use the operator's git credentials; only the PR's author changes. Commits keep their authors.
- Cloud sessions are unchanged: Copilot opens its own PRs.

## Amendment: the session record
On the stand-in's first App-authored PR, "Agent PR commits its return file" failed: a PR whose author is a `[bot]`
is an agent PR, and an agent PR must add its session's record (ADR-0082). A cloud session's last commit adds it,
and afs-worker commits it locally; the orchestrator's record stayed untracked in the clone.

- `afs-gh` notes each branch it opens a PR for in `$AFS_HOME/opened-branches`.
- `afs-orchestrate` now waits for the Copilot session instead of replacing itself with it. When the session ends
  it commits the records this session wrote (`.migration/costs/*.json` changed since it started, nothing else) to
  each noted branch, in a throwaway worktree so the clone's checkout is untouched, and pushes.
- `afs-orchestrate --commit-record BRANCH` does only that, for a PR a session opened before it could.
- The push makes the head new, so the approver reviews after it.

GitHub allows one open PR per head and base. To move a PR the operator's login opened to the App, close the old PR
first, then open the new one.


## Amendment: a resumed session's record
The orchestrator is long-lived and resumed, so its `<session>.json` was already on `main` from an earlier PR. The
first `--commit-record` overwrote it with the session's later, cumulative snapshot. That is a modification, which
ADR-0021's append-only check refuses, and it adds no record, which ADR-0082 needs.

When the branch already has `<session>.json`, the later snapshot is committed as a new file,
`<session>.<recorded UTC>.json`. A snapshot the branch already holds, under either name, is not committed again.
afs-costs already keeps each session's latest snapshot, keyed by its log and session id, so nothing is counted
twice and the append-only rule stays as it is.

## Amendment: issue actions
Epic #33 was closed by the orchestrator, but its timeline showed the operator's login. Only `gh pr create` went
through the App.

- `gh issue close|comment|reopen|edit|create` now also run as the App, but only when the App's installation has
  Issues: Read and write. The minted token reports its permissions, and the cache keeps them.
- Without that permission, they run as the operator, with a notice. Granting it is optional: it only changes who
  the timeline shows.
- An issue action that assigns (`--assignee`, `--add-assignee`, `--remove-assignee`) always runs as the operator,
  because assigning the Copilot coding agent needs a person's token.
- `gh api` calls stay the operator's. They can't be classified reliably.

A snapshot's file name keeps whole seconds only: `<session>.<YYYYMMDDTHHMMSS>Z.json`.


## Amendment (M7, run 56)
`afs-gh` refuses to reopen an issue that a person closed (`gh issue reopen`, or `gh api` setting `state=open`), with
exit 3 and a message telling the session to report the conflict. Run 56's orchestrator reopened #167 an hour after
the operator closed it with a ruling, because its prompt predated the ruling. A person's close is the newer
decision. An issue an agent closed (a bot or Copilot) may still be reopened. The operator reopens outside the
session.

## Amendment (M7, write-slice runs 64–65)
An in-session Auditor audits in a dedicated worktree, and a fresh worktree has no `.source`, the untracked pinned
source. Run 64's Auditor linked it by hand. Run 65's didn't, and stopped at setup. `afs-worktree add PATH --commit
SHA` now makes the worktree and links `.source` after checking that its HEAD is that commit's `source.lock` SHA.
It refuses if the link wouldn't be ignored (a pin before #410). `afs-worktree remove PATH` removes it. The
slice-acceptance skill says to use it.
