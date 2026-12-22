# ADR-0101: Bootstrap onboards a missing stack

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-22
- Source: the operator (M7, #329); builds on ADR-0012 (gaps stop the migration), ADR-0020 (graph gate), ADR-0025 (Graphify), ADR-0100 (packs by side)

## Context
Supporting a new stack means harness work: a graph enricher, a mutation driver, a runtime check, skills. Today
someone writes those by hand, and nothing tells them what the source actually needs. The operator asked whether
bootstrap could do it, after Understand Anything and Graphify have read the source; both work for any language.

Generating the support inside each migration has three problems:
- **The agent would grade itself.** The enricher decides what the graph gate checks, and the mutation driver
  decides whether tests count as strong. Written in the same session that must then pass them, the bar moves with
  the work.
- **Results wouldn't be repeatable.** Two targets on one stack would pass different gates.
- **Fixes wouldn't spread,** and the second migration on a stack would pay for the work again.

## Decision
Bootstrap is the trigger. The harness gets the result.
1. **Graph first, as now.** Understand Anything and Graphify graph the source.
2. **Gap report.** A tool lists what the selected packs (ADR-0100) leave uncovered:
   - declared stacks with no pack;
   - entry points that reach no data;
   - frameworks the graph shows that no rule covers;
   - a side with no mutation driver, coverage format or runtime entry.
3. **Draft.** An onboarding agent (the `afs-stack-onboarding` skill) drafts the missing pack as a **pull request to
   the harness's `stacks/`**, never into the target. It includes golden fixtures cut from the real source: small
   excerpts with the graph links the rules must produce.
4. **Proof the agent didn't write**, in harness CI:
   - **recall:** entry points the Understand Anything layer or recorded legacy exchanges found, but the rules leave
     unlinked, are misses;
   - **drills:** `afs-drill` breaks something on purpose and the new gate must catch it, for example a planted
     surviving mutant;
   - **golden fixtures:** the rules must produce the fixtures' links exactly.
5. **Review.** The operator reviews and merges the pack PR. It's released and pinned, and bootstrap continues.

A source whose stacks all have packs skips steps 2 to 5.

## Consequences
- Gates stay deterministic and reviewed, and every target on a stack runs the same ones.
- The first migration on a new stack waits for a reviewed pack. That wait is the human check that keeps the gates
  trustworthy.
- The proof checks need evidence beyond the agent's own: the graph's LLM layer, recordings, drills. A stack with
  none of them gets a pack only on review.
- The packs' rules have to be data where possible (ADR-0102 adds LLM resolutions for what they can't express), so
  most of a new stack is a rule pack and settings, not code.

## Amendment: fixtures never carry private code

The harness is public, and the first migration on a new stack may be a customer's private code. Golden fixtures
are therefore small code written for them, reproducing each construct, or excerpts of a source whose license
allows it. A customer's code, names or schema never go into a fixture, a rule or a pack PR, which reports
per-rule counts on the source instead. `tools/stack_onboard.py` drafts the pack, its rule pack and fixtures in a
harness clone, and checks every pack's rules against its fixtures in harness CI; the `afs-stack-onboarding` skill
is the procedure.
