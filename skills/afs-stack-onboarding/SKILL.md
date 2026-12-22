---
name: afs-stack-onboarding
description: How to onboard a stack the harness has no pack for (ADR-0101) — read the gap report, draft the missing stack pack in a clone of the harness (pack file, graph rule pack, golden fixtures), try it on the source, open the harness PR for the operator to review. Load it when bootstrap or stack_gaps.py names a stack no pack matches or covers, or a side whose entry points reach no data.
---

# Onboard a stack: draft its pack

A target's migration can't start on a stack the harness doesn't know: bootstrap stops on a declared stack no
pack matches or covers (ADR-0100), and the checklist records it as a `stack-pack` gap. You draft the missing
pack **in the harness**, never in the target, so every target on that stack runs the same reviewed rules.

**Where this runs.** You need a clone of the harness repository (`martins-vds/ai-factory-swarm`) next to the
target, and a user who can open a PR there: locally (the Program Orchestrator with the operator, or a local
worker), not in a Copilot session on the target, which can't push to the harness.

## Never copy private code into the harness
The harness is public. Fixtures are **small code written for them**, reproducing the construct (a controller
action with an attribute route, a context with two sets), or excerpts of a source whose license allows it (MIT,
Apache-2.0, a public stand-in). A customer's code, names or schema never go into a fixture, a rule's comment or
a PR description. Rules match the framework's conventions, not one project's names (ADR-0023).

## Procedure
1. **Read the gaps.** In the target, with its source graph built:
   `python .migration/harness/tools/stack_gaps.py --side source --out .migration/evidence/stack-gaps-source.yaml`
   (and `--side target` once the target has code). Note:
   - the unmatched stacks, and for each the layer it belongs to: a **language** (runtime, coverage format,
     mutation driver, build outputs), a **framework** (graph rules, skills), or a **bridge** (knowledge that only
     holds for a pair, e.g. one database to another);
   - each language's missing support;
   - the entry points that reach no data: the cases the graph rules must cover.
2. **Choose what to draft.** One pack per unmatched stack that needs one. A stack the harness only needs to
   know about (a build tool, a server) goes into an existing pack's `covers` instead. Language support the
   harness lacks in code (a mutation driver, a layering reader, a runtime entry) is a harness change of its own:
   name it in the PR, don't work around it in a pack.
3. **Draft the files**, in the harness clone, on a branch `stack/<name>`:
   `python tools/stack_onboard.py draft --name <name> --layer <layer> --side <side> --matches '<pattern>'
   [--language c_sharp --files '**/*.cs'] --gaps <the target's stack-gaps YAML>`
   It writes `stacks/<name>.json`, `tools/rules/<name>.yaml` and `tests/fixtures/stacks/<name>/`, as skeletons.
4. **Fill the pack** (`stacks/<name>.json`): `matches` and `covers` patterns for how profiles name the stack and
   its satellites; `graph.require` (the node and edge types this side's graph must have); stack skills pinned
   like any other (`sources` with a commit, a license, roles; check with `tools/check_lock.py --lock
   stacks/<name>.json --base skills.lock.json`); for a language pack, `source_build_outputs` and the tools its
   gates need, pinned.
5. **Write the graph rules** (`tools/rules/<name>.yaml`, format in `tools/graph_rules.py`): tables, endpoints,
   pages, reads and writes, routes, from the framework's documented conventions. Where a construct can't be
   classified by a pattern (routes registered in code, a custom attribute), write an `ask` rule rather than a
   guess (ADR-0102): its answers are recorded, and stay provisional until confirmed.
6. **Write the fixtures** (`tests/fixtures/stacks/<name>/source/`): the smallest code that exercises every
   rule, including a negative case per rule (a matching name in a comment or string, a generated file under
   `obj/`). Then `python tools/stack_onboard.py check --name <name> --write` records what the rules produce in
   `expected.yaml`. **Read it line by line**: every node and edge must be one the framework really implies.
   Fix the rules, not the expectation, until it is. Then `check --name <name> --drill`: with each rule taken out in
   turn, the fixtures must notice; a rule they don't pin needs a case.
7. **Try it on the source**, in the target, without changing its graph:
   `python <harness>/tools/graph_rules.py <harness>/tools/rules/<name>.yaml --root .source --graph
   .migration/graphs/source/full/knowledge-graph.json` — the count per rule, what stayed unresolved, and the
   ask constructs still pending. Rerun `stack_gaps.py` with the draft (`enrich_graph.py --rules`) and compare
   the data-less entry points: each that remains is a missing rule or an entry point that touches no data;
   say which in the PR. The report's **recall** section checks every request the recorded legacy exchanges make:
   each must reach an endpoint that reaches data, and a miss there is never "touches no data". Confirm the `ask`
   answers those recordings exercise: `graph_rules.py … --resolutions … --confirm-from
   .migration/characterization/source`.
8. **Open the harness PR** (`stack/<name>`): what the gap report showed, what the pack covers and doesn't, the
   per-rule counts on the source (numbers only, no customer names), the remaining data-less entry points, and
   any harness code change it needs. The harness CI runs `stack_onboard.py check` on every pack's fixtures.
9. **After the operator merges it:** the dispatcher re-runs bootstrap from the new release, the checklist's
   `stack-pack` gap becomes `met` (keep its `ticket`; the harness closes the issue), and the source graph is
   rebuilt with the pack.

## What you don't do
- Don't put a rule pack, a pack file or a fixture in the target.
- Don't weaken `graph.require` to make a gate pass: a side that can't reach its data is the finding.
- Don't confirm an `ask` rule's answers yourself: a recording, a characterization test or the operator does.
