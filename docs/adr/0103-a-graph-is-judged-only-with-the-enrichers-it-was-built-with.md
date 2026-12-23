# ADR-0103: A graph is judged only with the enrichers it was built with

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-22
- Source: M7 (#329), re-pinning the .NET stand-in; builds on ADR-0020 (graph gate), ADR-0101 (rule packs)

## Context
The re-pin of `ai-factory-dotnet-target` added the `aspnet-mvc5`, `azure-functions` and `efcore` rule packs.
It also made the profile require tables, endpoints and pages of the source graph.

The committed source graph was built before those packs existed, so it had none of them, and the graph gate failed
the PR. The PR could not fix that. The graph is built by AFS understand on the base branch, after merge, and the
build uses an LLM, so it can't run inside the PR's checks.

A second tool broke in the same re-pin. `check_entry_points.py` ran the profile's target enrichers by looking
them up among the hand-written ones only, and crashed on a rule-pack name.

## Decision
1. **The graph says how it was built.** `enrich_graph.py` already records the enrichers it ran in
   `project.afsEnrichment.enrichers`. The graph gate compares those with the profile's `graph.enrich.<side>`.
2. **A graph built without some of the profile's enrichers is stale.**
   - On an ordinary PR, the gate warns. The warning names the missing enrichers and the rebuild, and it repeats
     what the stale graph lacks. The PR is not failed for what only the rebuild can supply.
   - With `--require-graph`, or at acceptance, a stale graph fails. A slice is never accepted on a graph that
     couldn't show what the profile asks of it.
   - A graph that doesn't record its enrichers is judged as before.
3. **One way to run an enricher.** `enrich_graph.run_enricher(g, root, name, resolutions)` runs a hand-written
   enricher or a rule pack by name. Any tool that builds a graph from `graph.enrich` calls it, so a rule pack works
   wherever a hand-written enricher does. `check_entry_points.py` now uses it, with the side's recorded answers.

## Consequences
- A re-pin that adds a stack pack can merge. The graph then rebuilds on the base branch, and the next PR is judged
  on the full graph.
- Without that rebuild, the warning shows on every PR, and the next acceptance fails.
