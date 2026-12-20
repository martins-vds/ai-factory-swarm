# ADR-0092: Interface rules are proven by the spec, business rules by use-case tests

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: LI-03's handoff (synthetic #232); amends ADR-0043, ADR-0045 and ADR-0061

## Context
The Migrator proves every rule in its capabilities' ledger entries with a test that calls the use case
directly, using input the rule must refuse (ADR-0045). The Characterizer writes those same ledger rules, and
the spec cases cite them (ADR-0061).

For the About page, the rules are facts of its HTTP interface: it answers with a trailing slash, to HEAD and
to OPTIONS, and it ignores a query string. No use case stands behind them and no input is refused, so no such
test can exist. The spec cases prove them, and they pass. LI-03 made all 70 cases pass with green gates, then
handed off rather than invent proofs. Removing the rules would have broken the spec.

## Decision
1. **A ledger rule has a `kind`.**
   - `business`, the default, is something a use case decides. It is proven by a use-case test with input it
     refuses, as before.
   - `interface` is a fact of the public interface alone, such as a route, a method or content negotiation.
     It is proven by the spec cases that cite it.
2. **The Characterizer marks interface rules** as it writes them. Such a rule needs at least one spec case;
   `no_spec` doesn't excuse it, because a case is its only proof (`afs-spec check --require`).
3. **The Migrator's return lists business rules only.** `validate.py` asks no use-case test for an interface
   rule. A capability whose rules are all interface rules counts as covered.
4. **Session records stay in scope.** The migration contract says what the harness tools write under
   `.migration/evidence/` is always in scope and committed with the work. The finish check also accepts the
   ticket's flaky record, as CI already did. LI-03 had left out its mutation survivors.

## Consequences
- A capability that is only an interface, such as a static page or a route, can finish without invented
  use-case tests, and its spec still proves every rule.
- Calling a rule `interface` claims that no use case decides it. A reviewer checks that claim like any other
  ledger change. A rule that refuses input stays `business`.
