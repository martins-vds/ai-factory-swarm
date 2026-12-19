# ADR-0084: The stack refresh pushes with a GitHub App token

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-18
- Source: operator decision, 2026-12-18, after the synthetic target's `AFS_STACK_TOKEN` stopped working;
  amends ADR-0038 (the push token) and ADR-0039 (mitigation 1)

## Context
**AFS stack refresh** (ADR-0038) merges `main` into stacked PRs, and its pushes must start CI. A push made with
the workflow's own `GITHUB_TOKEN` starts no workflow run. So the refresh pushed with `AFS_STACK_TOKEN`, a
fine-grained personal token. Such tokens expire. The synthetic target's token stopped working, and from then on
every push to `main` failed the refresh ("could not read Username"), until someone noticed and made a new one.
Nothing in the setup said when it would happen again.

That token had two further weaknesses:
- **Missing permission:** it was described with Contents and Pull requests only. Merging `main` into a stacked
  branch often brings workflow-file changes (harness rollouts), and GitHub refuses those without the Workflows
  permission.
- **Personal identity:** it acted as the operator personally.

## Decision
1. **The refresh pushes with a GitHub App token.** The operator creates one GitHub App and installs it only on
   the target repositories. Each target gets the repository variable `AFS_APP_CLIENT_ID` and the secret
   `AFS_APP_PRIVATE_KEY`.
   - **Minting:** each run mints a token with `actions/create-github-app-token@v3`.
   - **Scope:** with no owner or repository list, the token covers only the repository the run is in.
   - **Permissions:** it's limited to **Contents**, **Pull requests** and **Workflows** write.
   - **Lifetime:** the token lasts an hour and is revoked when the job ends. Nothing long-lived expires; the
     private key is rotated by choice, not by a deadline.
2. **The personal token is a fallback.** When the app isn't configured, the workflow still uses
   `AFS_STACK_TOKEN`, with a warning that names the app setup. With neither, it fails with the setup steps, and
   pushes nothing.
3. **Setup is written down.** `docs/operator-setup.md` covers creating the app, its permissions, installing it on
   targets only, the two settings and how to check them. Bootstrap's operator checklist names the app.
4. **ADR-0039, mitigation 1, becomes:** the app is installed only on target repositories, with only these
   permissions; one app per target where stricter isolation is wanted. `main` stays protected by a ruleset, so
   even a leaked key can't change it directly.

## Consequences
- The refresh no longer breaks on a date nobody tracks, and merge commits are pushed as the app, not as a person.
- Stacked PRs that carry workflow changes can be refreshed.
- **The private key is broader than a per-repository token:** anyone holding it can mint tokens for every
  repository the app is installed on. Installing it only on targets, protecting `main`, and ADR-0039's approval
  of agent workflow runs bound that. One app per target removes it.
- Local workers don't change this. Stacked PRs from local sessions need the same refresh, which runs in Actions.
