# ADR-0094: A PR's new entry points are owned by a slice before it merges

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-20
- Source: synthetic LI-ACCEPT2, acceptance run 50637317358; amends ADR-0026

## Context
ADR-0026 has the graph gate fail on a target endpoint that no slice owns. That gate runs only at acceptance,
on a graph built for that commit.

LI-03 added five About-page routes: `GET /about/`, and `HEAD` and `OPTIONS` on `/about` and `/about/`. Every
per-PR gate passed and the stack merged. Acceptance then failed on the five routes, and a Planner ticket
(LI-04) had to be opened to list them in the slice. By then the Migrator session that wrote them was long
gone.

## Decision
`check_entry_points.py` runs in the per-PR gates job.
- It builds an endpoints-only graph of the target from the profile's deterministic enrichers
  (`graph.enrich.target`; no LLM, no Understand-Anything run). It does this at the PR's base and at its head.
- It applies the graph gate's ownership rule (`graph_gate.unowned`) to the head, with the slices as the PR
  leaves them.
- It fails on each endpoint that is new in the PR and owned by no slice. The message names the endpoint and
  its file, and gives the fix: list it in the slice's `entry_points.target`.
- Endpoints that were unowned before the PR stay the acceptance gate's business, so an unrelated PR isn't held
  up by them.

The finish check runs the same tool against the session's newest base point. A session that adds such routes
is told before it finishes. It fixes the slice file if its ticket owns it; otherwise it writes a handoff that
names the endpoints.

## Consequences
- The routes LI-03 added would have failed LI-03's own PR, with the fix in the message.
- The check is only as good as the enrichers. A route an enricher doesn't extract isn't checked until
  acceptance, which still runs the full gate.
- A target with no `graph.enrich.target` skips the check and says so.
