# ADR-0102: LLM-resolved graph links are recorded, replayed and confirmed

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-22
- Source: the operator (M7, #329); builds on ADR-0020 (graph gate), ADR-0067 (recorded exchanges), ADR-0101 (onboarding)

## Context
Graph enrichers turn source code into links: endpoints, pages, tables, reads and writes. M7 moves them to
tree-sitter rule packs (ADR-0101), but rules miss what code configures at run time:
- routes registered in code;
- reflection;
- conventions on a base class;
- a framework the pack has never seen.

The operator asked for an enricher that can ask an LLM a narrow question when its rules can't decide, with web
search to read the framework's documentation, and get the answer back in a structured format.

An answer that changes from run to run, or that counts as proof by itself, would make the graph gate depend on
the model. That would be the self-grading problem of ADR-0101 again.

## Decision
**Ask once, record, replay, confirm.**
1. **Ask.** When a rule pack's `ask` rule matches a construct its other rules can't classify, `enrich_graph.py`
   sends one question through the Copilot SDK, the path `understand.py` uses. The question carries the code
   excerpt, the graph around it and a JSON schema. For example:
   `{kind: endpoint|page|table|none, route, http_method, reads[], writes[], sources[], confidence}`.
   The model may search the web.
2. **Record.** The schema-valid answer is committed as a **resolution** in
   `.migration/graphs/<side>/resolutions.yaml`, with:
   - the construct's file, span and content hash;
   - the model and the date;
   - the cited sources.

   A resolution whose code has changed is stale, and it's asked again. A construct the onboarding flow sees resolved
   the same way more than once becomes a candidate rule in the pack's PR.
3. **Replay.** Graph builds and CI read the committed resolutions and **never call a model**. Two builds of the
   same code give the same graph.
4. **Confirm.** A link from a resolution is **provisional**. Planning and analysis use it, marked as such. It counts
   toward the graph gate only when evidence the model didn't produce confirms it:
   - a recorded legacy exchange that exercises it (ADR-0067);
   - a characterization test that reaches it;
   - the operator's review, recorded on the resolution.

## Consequences
- Enrichers get the flexibility of a model without the graph gate depending on one.
- Asking costs premium requests, once per construct and code version. Resolutions are reviewable in PRs like any
  other graph change.
- A slice whose anchors rest on provisional links can be planned, but not accepted, until they're confirmed.
- Web content reaches the model, not the harness: only schema-valid answers are recorded, and the cited sources are
  kept so a reviewer can check them.
