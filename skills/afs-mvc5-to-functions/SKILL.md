---
name: afs-mvc5-to-functions
description: How to move ASP.NET MVC 5 controller actions to Azure Functions (.NET isolated worker, HTTP triggers) slice by slice — which actions become which functions, the route and verb map, how to hold the result to recorded legacy behaviour with when.replay.as when the API answers differently on purpose (redirects, form pages, validation, antiforgery), and EF6 to EF Core inside a function app. Load it when the source is ASP.NET MVC 5 and the target Azure Functions, for planning, characterization, migration or review.
---

# ASP.NET MVC 5 to Azure Functions

This is the pair's own knowledge. Read `afs-dotnet-modernization` first for the general .NET Framework to modern
.NET map; this skill covers only what changes because the target is a set of HTTP-triggered functions rather than
an MVC app.

**The shape of the move.** An MVC app serves pages: a GET renders a form, a POST validates it and redirects. A
function app serves an API: each request does one thing and answers with data and a status. Moving a subset of
endpoints is a *redesign at the edge* with the behaviour underneath kept. Every place where the answer changes on
purpose is a decision for the ledger, made before the code (ADR-0062), not something the Migrator discovers.

## 1. Which actions become which functions

| MVC 5 action | Function (convention) | Notes |
| --- | --- | --- |
| `GET Books/Index` | `GET /api/books` | The list, as data. Keep the legacy filter and order (e.g. active only, by title) |
| `GET Books/Details/{id}` | `GET /api/books/{id:int}` | 404 for a missing id stays 404 |
| `GET Books/Create` (the empty form) | none | A form page has no API counterpart; whoever renders the UI owns it |
| `POST Books/Create` | `POST /api/books` | 201 with the new record (and `Location`), not a 302 to the list |
| `GET Books/Edit/{id}` (the filled form) | none, or the Details function | |
| `POST Books/Edit/{id}` | `PUT /api/books/{id:int}` | Copy only the editable fields onto the stored record |
| `GET Books/Delete/{id}` (the confirmation page) | none | |
| `POST Books/Delete/{id}` (`[ActionName("Delete")]`) | `DELETE /api/books/{id:int}` | 204; decide what deleting a missing id answers |

One function class per controller, one `[Function]` per action that survives, named for the action
(`ListBooks`, `GetBook`, `CreateBook`, `UpdateBook`, `DeleteBook`). Routes are under the host's `/api` prefix
unless `host.json` changes it. Endpoints outside the slice stay on the legacy app: the slice's scope is the
endpoints its ledger entries name, and the graph shows which tables they reach.

## 2. Holding the functions to recorded behaviour

Recordings come from the legacy app on Windows (ADR-0104) and are replayed on Linux (ADR-0105). Replay compares
the recorded status and body, so use it exactly where the API is meant to answer *the same*:

- **Same status, same data, different route**: replay with `as`. `GET /Books/Details/1` → 200 and
  `GET /Books/Details/9999` → 404 replay as `as: {path: "/api/books/{id}"}` with `body: text` when the function
  still answers HTML, or `body: ignore` plus `then.json` naming the values the page showed when it answers JSON.
- **The answer changes on purpose** (a 302 becomes a 201, a re-shown form becomes a 400): don't replay. Write the
  ledger decision first ("Create answers 201 with the record instead of redirecting to the list"), then a spec case
  that states the new answer, and a case that checks the *effect* the recording proves, e.g. the next list
  contains the new book. The recording stays the evidence of what the effect was.
- **Form posts**: `as: {path: "/api/books", form_as_json: true}` sends the recorded form fields as JSON, so
  the same inputs are used even where the status is stated rather than replayed.

| Legacy answer (recorded) | Function answer | How the spec holds it |
| --- | --- | --- |
| 200 page for a record | 200 with the record | replay `as`, `body: ignore`, `then.json` for the fields |
| 404 for a missing record | 404 | replay `as` |
| 302 to the list after create/edit/delete | 201 / 204 | ledger decision; stated status; a case checking the effect |
| 200 with the form re-shown and errors (validation) | 400 with the errors | ledger decision; stated status; same invalid inputs (`form_as_json`) |
| 500 for a POST without the anti-forgery token (a legacy quirk) | depends on the API's protection | quirk ticket; never replayed as the target's behaviour |

## 3. What a function doesn't do for you

- **No antiforgery.** A JSON API has no form token. Decide its protection instead (function keys via the
  `AuthorizationLevel`, or Microsoft Entra ID), and record it as the ledger decision that replaces "a forged POST is
  refused". The legacy 500 for a token-less POST is a quirk, not a requirement.
- **No automatic model validation.** MVC ran `DataAnnotations` validation before the action and set
  `ModelState`. In a function, read the body into a request type and validate it yourself (for example
  `Validator.TryValidateObject(..., validateAllProperties: true)`), then answer 400 with the errors. The same
  invalid inputs that the legacy form refused must still be refused.
- **No `[Bind]`.** Bind a request type that has only the fields a caller may set; the creation date and the id
  aren't on it.
- **No `ViewBag`, no Razor.** Anything a view computed (a user-agent banner, formatted dates) is either data in
  the answer or out of scope; say which in the spec.

## 4. The function app

- **Project file (.NET 11)**: `<Project Sdk="Azure.Functions.Sdk/1.1.0">` with `<TargetFramework>net11.0</TargetFramework>`,
  a `FrameworkReference` to `Microsoft.AspNetCore.App`, and `PackageReference`s to `Microsoft.Azure.Functions.Worker`
  and `Microsoft.Azure.Functions.Worker.Extensions.Http.AspNetCore`. **Not** the `Microsoft.Azure.Functions.Worker.Sdk`
  package: on .NET 11 it fails the build ("Targeting .NET 11 is not supported … Migrate to the 'Azure.Functions.Sdk'
  MSBuild SDK"), and the new SDK needs neither `OutputType` nor `AzureFunctionsVersion` (both removed). Checked on
  ubuntu-latest in M7.
- **Host setup**: `FunctionsApplication.CreateBuilder(args)` with `ConfigureFunctionsWebApplication()` for ASP.NET
  Core integration, so functions take `HttpRequest` and return `IActionResult`. `Program.cs`, the functions and
  `host.json` are the same under either SDK.
- **EF Core**: register the context in `Program.cs` (`builder.Services.AddDbContext<...>(o => o.UseSqlServer(...))`)
  and take it in the function class's constructor; it's scoped to one invocation. The connection string comes from
  app settings (`ConnectionStrings__<Name>`, or a Key Vault reference), `local.settings.json` locally.
- **No schema work on start.** The legacy `DropCreateDatabaseIfModelChanges` initializer has no place in a function
  app: a cold start must never create, drop or seed a database. Schema changes are migrations, run as their own step;
  test data is the spec's `given` or the serve config's `reset` (ADR-0105).
- **Async all the way**: `ToListAsync`, `FindAsync`, `SaveChangesAsync`; no `.Result` or `.Wait()`.
- **Linux**: the function app runs on Linux, so `DateTime.Now` is UTC unless a time zone is set, which changes the
  legacy local creation time; decide it in the ledger (see `afs-dotnet-modernization` §5).

## 5. Running it for specs

The `azure-functions` pack installs Azure Functions Core Tools (pinned, checked by sha256) in every session, the
gates and acceptance, and its `serve` block starts the app with `func start --port {port}` from the function
project's folder, for afs-spec's HTTP adapter (ADR-0105). Set `spec.adapter: http` in the profile, and a `reset` in
`spec.serve` that seeds the test database, with `given.state` for cases that need other data.

What the M7 probe on ubuntu-latest showed:
- HTTP triggers need no `AzureWebJobsStorage` locally; `local.settings.json` needs only
  `FUNCTIONS_WORKER_RUNTIME: dotnet-isolated`.
- `dotnet run` launches the host through Core Tools, so it needs them too (AZFW0100 without).
- A route constraint like `{id:int}` answers 404 for a non-number (`/api/books/abc`) before the function runs.
- **A local host doesn't enforce function keys** unless started with `func start --enableAuth`. A call with no key
  to an `AuthorizationLevel.Function` route got 200 without it, so "a call without its key is refused" can't be a
  spec case (replay runs the host without keys). The M7 stand-in proved it with a real-host test instead, with
  `--enableAuth` on (401, nothing saved) and off (the normal answer), under an operator ruling. The ledger rule then
  carries `no_spec` with `no_spec_ruling:` (ADR-0092 amendment). Accepting a valid key stays the platform's job.
- **Real-host tests wait for the host.** A test that starts `func start` must wait until the host is listening and a
  probe route answers before its first request. Without that wait, the first test to run failed on about one CI run in
  three with a socket error about 5 s after start (M7 stand-in #201: a shared readiness helper). Give the wait a
  deadline, and report the host's output when it times out.
