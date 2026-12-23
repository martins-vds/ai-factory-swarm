# Golden fixtures: efcore

Small code in `source/` that the `efcore` rule pack must understand, and the nodes and edges it must produce in `expected.yaml` (ADR-0101). The code is written for these fixtures, or cut from a source whose license allows it: never from private customer code.

## Cases

`source/src/Shop.Data` is a small EF Core data layer written for these fixtures: `DbSet`s declared as an
expression-bodied `Set<T>()` and as auto-properties, an async read, `AddAsync` + `SaveChangesAsync`, a tracked write
(`FindAsync` then `SaveChangesAsync`), a bulk `Where(...).ExecuteDeleteAsync()`, `Set<T>()` in a query, and a
`Remove` inside a string (no write).
