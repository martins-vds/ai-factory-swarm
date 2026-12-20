# ADR-0098: The source is read with the AFS GitHub App first

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-20
- Source: the operator; extends ADR-0084

## Context
ADR-0084 gave the stack refresh a short-lived token from the AFS GitHub App, keeping the personal token
`AFS_STACK_TOKEN` only as a fallback with a warning. A private source was still read only with
`SOURCE_READ_TOKEN`, a personal token that expires. Three workflows use it: Copilot setup steps, AFS understand
and AFS snapshot.

## Decision
Each of those workflows asks the AFS GitHub App for a token before it checks out the source:
- **The token:** limited to the source repository (`owner` and `repositories` from `.migration/source.lock`) and
  to Contents: Read.
- **The order:** the app's token, then `SOURCE_READ_TOKEN`, then the workflow's own token (public sources).
- **When the app can't help:** if it isn't set up, or isn't installed on the source (the step continues on
  error), the next credential is used. A step logs which one it used, with a warning when it falls back to the
  personal token.
- **No source:** a source kept in the target repository, or no `source.lock` yet, skips the app step.

The stack refresh already works this way (ADR-0084).

## Consequences
- The operator installs the app on the source repository too, and adds `AFS_APP_PRIVATE_KEY` to the `copilot`
  environment for Copilot setup steps. `SOURCE_READ_TOKEN` can then be deleted.
- The app's private key can mint any permission the app holds on every repository it's installed on. The
  workflows request read only. A stricter setup uses a second, read-only app for sources, as
  docs/operator-setup.md says.
