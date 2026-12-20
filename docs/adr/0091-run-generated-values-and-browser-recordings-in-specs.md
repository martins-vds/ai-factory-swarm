# ADR-0091: Run-generated values are masked, and browser recordings are evidence

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: the operator's rulings on the LI-01 handoff (synthetic #224); extends ADR-0067

## Context
In LI-01 the Characterizer stopped on two questions:
- The legacy app's OPTIONS answer for `/about` (a WADL document) contains the legacy server's own port, which
  changes on every run. Its ticket said not to mask recorded values, so it couldn't replay the exchange.
- Its browser recording, `browser.json`, holds a list of pages rather than request/response exchanges, which
  a replay case can't read.

## Decision
1. **Values the legacy run itself generates are masked, not ruled on.** A replay's `mask` covers the legacy
   server's own port or host in a body (an OPTIONS/WADL answer, an absolute URL), and a per-run id or
   timestamp.
   - Each mask is narrow: that exact pattern in its context.
   - The case says which run-generated value it masks, in its title or a comment.
   - Behaviour is never masked: a status, a field's value, a message, a rule's result. Those stay recorded and
     ruled on as quirks, as before.
2. **Browser recordings are evidence, not replays.** A page-by-page browser capture backs the ledger entry and
   the quirks. The spec replays the HTTP exchanges behind those pages. No browser replay case type is added.

## Consequences
- A ticket's "don't mask recorded values" means behaviour. Run-generated values are out of its scope.
- Specs stay HTTP-level and runnable without a browser. What a browser showed is checked through the
  exchanges that served it, and through the ledger's evidence.
