# ADR-0105: Specs replay against the target as a running HTTP app

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-22
- Source: M7 (#329); builds on ADR-0061 (customer spec), ADR-0067 (replay), ADR-0078 (setup requests),
  ADR-0104 (recording on another runner)

## Context
`afs-spec` runs a slice's cases through a stack adapter. The only adapter was Django's: an in-process test client,
a transaction rolled back per case, and a clock it can freeze.

The M7 target is Azure Functions on .NET 11, and it has no in-process client that Python can drive. Its recorded
oracle also sits on other routes: the legacy `GET /Books/Details/1` becomes a Function on `/api/...`. A replay
sent the recorded path unchanged, so it could never reach the migrated endpoint.

## Decision
1. **An `http` adapter** (`afs_spec_http.py`; `spec.adapter: http`) starts the target and sends each case's
   requests to it over HTTP. Its serve config is the profile's `spec.serve`, else what bootstrap resolves from
   the target stack pack's `serve` (`.migration/harness/serve.json`). The config gives:
   - `start` (with `{port}`), `port`, `ready`, `ready_timeout`, `shell`, `env`, `cwd`;
   - `build`, run once;
   - `reset`, run before each case.

   The app is started and stopped the same way as `afs-record`, through `afs_serve.py`.
2. **What the adapter can't honour fails the case, with the reason.** It never skips:
   - `given.fixtures` and `given.commands`: there's no side channel into another process;
   - `given.clock`: a running app's clock can't be fixed per case;
   - `given.gateways`: its gateway addresses are fixed at start;
   - `when.command`.

   State is set up through `given.requests`, as ADR-0078 already prefers, and isolated by `reset`. Without
   `reset`, the runner says once that cases share state.
3. **`when.replay.as` sends a recorded request to the target's own route.** It takes `method`, `path` (with
   `{column}`) and `form_as_json`.
   - The recorded response stays the oracle: the status, media type and body are compared as before.
   - The mapping lives in the spec, which only a Characterizer ticket may change (ADR-0062). So the route the
     legacy behaviour is checked on can't be bent by the code being checked.

## Consequences
- Any stack that serves HTTP can be held to recorded legacy behaviour, without writing an adapter.
- Replays against a target that answers in another format (JSON for a legacy HTML page) compare `ignore` or
  `text` bodies, or state the values with `then.json`. That's the slice's design choice, made in its spec.
- No target pack has a `serve` block yet. The `azure-functions` pack gets one once the stand-in's first Function
  is served and replayed in a session, so its start command is proven rather than guessed.

## Amendment (2026-12-23): a named state per case
BCR-101 on the .NET stand-in couldn't hold both a seeded list and the empty active set. Every case got the same
`reset`, the slice had no write endpoint, and fixtures are refused. A case can now name **`given.state`**. The HTTP
adapter passes it to `reset` as `AFS_SPEC_STATE` and `{state}` (default `default`), so the reset command seeds that
state. A state without a `reset` fails the case. The Django adapter refuses `given.state`, because its state comes
from `fixtures`.

## Amendment (2026-12-23): the profile's serve merges over the pack's
BCR-102 couldn't wire its per-case `reset`. The profile's `spec.serve` replaced the pack's serve block outright,
so adding `reset` meant copying the pack's proven start command into the profile. The profile is the operator's
file, outside a Migrator's scope. Now the profile's `spec.serve` merges over the pack's `serve` key by key: the
operator names the `reset` command (the contract the Migrator builds to), and the pack keeps its start command.
`start` and `ready` are required in the merged result.

## Amendment (M7, write slice): captures, formats, and no silent clock
The Characterizer couldn't pin #89's write contract over HTTP (stand-in #97/#98):
- "createdDate is set on create and unchanged by PUT", and "a 201's `Location` names the created book", both
  need a value only the target knows;
- `format: date-time` wasn't checked;
- a setup request's `clock` was dropped silently by the HTTP adapter, contradicting the spec reference.

So:
- **Captures** (`afs_spec_capture.py`, every adapter). A setup request's `capture: {name: path}` keeps values from
  its answer: `headers.<name>`, or a dotted JSON path. `${name}` uses them later in the case: in setup requests,
  `when` and `then`. In `then`, `${response.<path>}` reads the case's own answer. A string that is only `${name}`
  keeps the value's type. An unknown name is an error. Paths may start with `${…}`, and `examples`'
  `{column}` placeholders leave `${…}` alone.
- **Formats are checked.** `then.schema` validates with a format checker, and `date-time` (RFC 3339) is
  registered from the standard library, since jsonschema checks it only with an optional package.
- **No silent clock.** `send_setup_requests` refuses a request with `clock` when the adapter gives it no way to
  set one, as the HTTP adapter already did for `given.clock`.
- **An empty body is assertable.** `then.empty: true` passes only when the body is zero bytes. Rulings #89 and
  #20 say a missing PUT or DELETE answers 404 with an empty body, and nothing could pin that: `text`/`not_text`
  test substrings, and a status-only case is refused. A case with `status` and `empty` checks a body, so the
  status-only rule accepts it.
- **A raw request body.** Ruling #89 says malformed JSON answers 400 with a problem body. A spec could send only
  `json` (always serialized as valid JSON) or `form`, so the Characterizer (stand-in #116/#117) couldn't send the
  input the ruling names. `body: "<raw string>"`, in `when.http` and in setup requests, is sent exactly as
  written, with the case's own `Content-Type` (default text/plain), by both adapters. It excludes `json` and
  `form`. This beats narrowing the ruling to what the runner could send.


## Amendment (M7, 2026-12-30): named commands

The stand-in's data slice needed to spec a loader (BCD-101, #279). The HTTP adapter refused `given.commands` and
`when.command`, so a data transfer had no customer cases. Now the serve config can name commands:
`commands: {<name>: <command line>}`, where `{args}` is the case's arguments, shell-quoted, and `{root}` the repo root.
They run in the serve `cwd` with the serve env, so they see the same database as the app.
- `given.commands` run after `reset` and before `given.requests`. Each must exit 0. So a case can say *"given the
  loader ran on this fixture, when GET /api/books/3, then …"*.
- `when.command` answers with its exit status and output (and JSON, when the output parses).
- A case only names a command. The profile's `spec.serve.commands` says how it runs, and the Migrator who builds the
  command fills that in. An undeclared name is refused with the reason.
