# ADR-0104: The legacy app is recorded on the runner it needs

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-22
- Source: M7 (#329); builds on ADR-0005 (characterization tiers), ADR-0067 (replay), ADR-0077 (append-only
  recordings), ADR-0100 (stack packs)

## Context
Tier-A characterization records the legacy app's answers through its public interface, and specs replay them
against the target. Until now the Characterizer ran the legacy app inside its own session, which is Linux.

The M7 source is ASP.NET MVC 5 on .NET Framework 4.8. It needs Windows, MSBuild with the 4.8 targeting pack, IIS
Express and SQL Server LocalDB, and it can't run in the session. A probe on GitHub's `windows-latest` image
(Windows Server 2025 with Visual Studio 2026) found all four. The app built, its database initializer seeded a
fresh LocalDB database on first start, and `GET /Books` answered 200 with the catalog.

## Decision
1. **The source stack pack says how to run the legacy app.** A pack's `recorder` gives:
   - `runner`, the GitHub runner label;
   - `shell`;
   - `build`, commands run in the source app's folder;
   - `start`, the long-running command that serves it, with `{port}`;
   - `ready`, a path that answers once it's up, and `ready_timeout`.

   The profile's `characterization.recorder` overrides it key by key. Bootstrap writes the result to
   `.migration/harness/recorder.json`, and installs the AFS record workflow on that runner. `aspnet-mvc5` records
   on `windows-latest`: NuGet restore and MSBuild, then LocalDB, then IIS Express.
2. **The Characterizer writes what to send; the runner sends it.**
   - Request files are `.migration/characterization/requests/<name>.yaml`, with named exchanges in order.
   - `form_from` fetches a page first and sends its hidden inputs, such as an anti-forgery token, with the form.
     Cookies carry over, as in a browser.
   - `afs-record` builds and starts the app, waits for `ready`, sends every request, and stops the app. It runs
     on Windows as on Linux, and a session can run it against an app it already runs (`--base-url`).
3. **Recordings stay append-only.**
   - Every request is sent, in order, so later exchanges see the state earlier ones built. Only exchanges the
     recording lacks are written.
   - An exchange already recorded whose answer has changed is reported as drift. It is never rewritten; changed
     behaviour gets a new name, or a quirk.
   - Each new exchange records when, on which runner, and at which source commit it was recorded.
4. **Recordings reach `main` by PR**, like the code graphs. The workflow runs when request files change on `main`,
   or on demand.

## Consequences
- A Windows-only legacy app gets tier-A evidence, and specs can replay it on Linux (ADR-0067).
- Replay against an Azure Functions target still needs a stack-neutral HTTP adapter for `afs-spec`, and a way to
  map legacy routes to the target's. Only Django has an adapter today. That is the next step of M7.
- A recording made on a fresh database depends on the seed data. The request file's order is the scenario.

## Amendment (M7, write slice): stacked recordings, and a fixed User-Agent
- **The record workflow can run on the Characterizer's branch.** Its PR (`afs/recordings-<run>`) then targets
  that branch: the recordings are the oracle the Characterizer's own PR goes on to read, so that PR can't merge
  first. `afs-merge` had no way to bring the recordings in, and the write slice stopped on #84 stacked on #83.
  `afs-merge recordings` now merges such a PR into the open branch it targets with `git merge --no-ff`, the way
  `verifier` does. It refuses a head that isn't `afs/recordings-…` and the default branch. `afs-merge work` on a
  stacked recordings PR names it.
- **A fixed User-Agent.** BookCatalog's Index prints the caller's User-Agent. urllib's default names the
  runner's Python, so the read recording drifted when the Windows image changed Python versions. `afs-record` now
  sends `Python-urllib/3.12`, the string the first recordings were made with, unless a request sets its own
  `User-Agent`.
