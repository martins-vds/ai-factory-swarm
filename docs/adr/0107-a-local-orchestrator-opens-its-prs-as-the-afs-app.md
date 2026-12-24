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
