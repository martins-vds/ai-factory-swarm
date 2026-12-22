# ADR-0100: Stack packs compose by side

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-22
- Source: the operator (M7, #329); builds on ADR-0012 (capability gaps), ADR-0020 (graph data links) and ADR-0057 (build outputs)

## Context
A target installs one stack pack today, named after a stack pair: `stacks/java-to-django.json`. Pair names grow
as sources × targets, yet almost nothing in the one pack depends on both sides:
- **source only:** `java-docs`, `java-junit`, the `java-ee` enricher, the source graph requirements, `target/` as
  the build output;
- **target only:** the Django skills, `pytest-coverage`, the `django` enricher, the target graph requirements, the
  shared `conftest.py`;
- **about a pair:** the Oracle → PostgreSQL skills, which concern the two databases, not Java → Django.

M7 onboards a new stack through bootstrap (ADR-0101). A pack named after a pair has to be written whole, both sides
at once, even when one side already exists. A C# → C# migration would put both sides into one pack, though
`dotnet` serves both.

## Decision
- **Three layers.** Each pack has one `layer`:
  - `language` (`python`, `java`, `dotnet`): the runtime and how to check it, coverage format, mutation driver,
    build output folders, test isolation;
  - `framework` (`java-ee`, `django`, `aspnet-mvc5`, `azure-functions`): graph rules and required node and edge
    types, and the stack's skills;
  - `bridge` (`oracle-to-postgres`): knowledge that only holds for a pair of stacks.
- **Sides.** A pack declares the side or sides it serves (`sides: [source]`, `[target]` or both), and its graph
  block per side. Django can be either side, and one `dotnet` pack serves both sides of a C# → C# migration.
- **Selection from the profile.** A pack declares what it `matches`: stack names from `source.stacks` and
  `target.stacks` (`django-5`, `aspnet-mvc-5`). Bootstrap selects every pack that matches a declared stack, and a
  bridge when both of its stacks are declared. `--stack-pack` stays, to force a pack the profile doesn't match.
- **A declared stack with no pack is a gap.** Bootstrap records it in `capabilities.yaml` and opens its operator
  issue, as for any capability (ADR-0012). The onboarding flow (ADR-0101) drafts that one pack.
- **The profile still states its graph block** (ADR-0020). Bootstrap checks it against the union of the selected
  packs' blocks for each side.
- **Splitting the existing pack** into `java`, `java-ee`, `python`, `django` and `oracle-to-postgres` must give the
  synthetic target and the pilot the same install. Re-pinning both proves it.

## Consequences
- n + m packs instead of n × m, and the onboarding flow writes the one missing pack, not a whole pair.
- A pack's skills, graph rules and runtime belong to one stack, so a fix reaches every target that uses that stack.
- Order matters where packs overlap (shared test files, build outputs): language, then framework, then bridge, then
  forced packs. Two packs writing the same shared file is a bootstrap error.
- `stacks/java-to-django.json` goes away after the split. Profiles keep working, because selection reads their
  stacks.
