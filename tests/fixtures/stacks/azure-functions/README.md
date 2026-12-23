# Golden fixtures: azure-functions

Small code in `source/` that the `azure-functions` rule pack must understand, and the nodes and edges it must produce in `expected.yaml` (ADR-0101). The code is written for these fixtures, or cut from a source whose license allows it: never from private customer code.

## Cases

`source/src/Garage.Functions` is a small isolated-worker app written for these fixtures: a `Route` with a
constraint (`vehicles/{id:int}`) and two verbs, a trigger with no `Route` (the function name), an any-verb trigger
with and without a `Route` (`proxy/{*rest}`, `Ping`), a timer trigger (no endpoint), a helper that isn't a function,
and an `obj/` file (skipped).
