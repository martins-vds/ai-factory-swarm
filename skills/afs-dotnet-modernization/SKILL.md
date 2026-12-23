---
name: afs-dotnet-modernization
description: How to carry an ASP.NET MVC 5 / .NET Framework 4.x app to modern .NET (ASP.NET Core, or Azure Functions on the isolated worker) without losing behaviour — what to assess first, the API map (System.Web, EF6, Web.config, Global.asax), the behaviour every such migration must keep, data and Linux hosting traps, and what each kind of check does and doesn't prove. Load it when the source stack is ASP.NET MVC 5 or .NET Framework, for analysis, characterization, planning, migration or review.
---

# Modernize a .NET Framework app

The source runs on .NET Framework 4.x with ASP.NET MVC 5 and usually EF6; it only runs on Windows (IIS or IIS
Express, often LocalDB). The target is modern .NET: ASP.NET Core, or Azure Functions on the isolated worker,
usually on Linux. Much of this guidance is adapted from Microsoft's
[.NET modernization workshop](https://github.com/microsoft/dotnet-modernization-for-beginners) (MIT; see
`ATTRIBUTION.md`), which takes the sample BookCatalog app from MVC 5 to ASP.NET Core MVC on .NET 10. Its sample
choices are marked as such below: decide for *your* app from its code, ledger and recordings, not from the sample.
The Azure Functions column and the Linux notes are the harness's own guidance.

## 1. Recognize what you're looking at

| Sign in the source | What it means for the migration |
| --- | --- |
| Non-SDK-style `.csproj` with `<TargetFrameworkVersion>v4.8` | The project file is rewritten, not edited: SDK style, `net<N>.0` |
| `packages.config` | Package references move into the project file; check each package has a modern build |
| `Web.config` (`connectionStrings`, `appSettings`, `system.web`, binding redirects) | Settings move to `appsettings.json` / app settings (Functions: `local.settings.json` locally, app settings in Azure); redirects don't move |
| `Global.asax`, `App_Start/*Config.cs` | Startup moves to `Program.cs`: services, routes, filters, database initialization |
| `using System.Web...` | The old web stack: every use needs an ASP.NET Core (or Functions) replacement |
| `DbContext` from `System.Data.Entity` | EF6: a different library from EF Core, not a package upgrade |

## 2. Assess before changing anything

- **Read an assessment's counts critically.** In the workshop's recorded run, the tool reported 0 NuGet packages
  while listing 7 package findings, and 89 "incompatible API" findings that were not 89 separate fixes. A count
  is a pointer to code to read, not an effort estimate.
- **Review binding redirects; don't copy them.** A package version and its assembly version can differ (a 13.0.3
  package can carry assembly 13.0.0.0), so a redirect that looks wrong may be right. Modern .NET doesn't use them.
- **Write the requirements down before planning**: in the harness, these are ledger rules and, at tier A,
  recordings (ADR-0104). "Keep the current pages and forms; don't redesign the interface" was the workshop's.
- **A planning approval is not an execution approval**, and neither implies deployment. The harness already
  enforces this split with tickets and gates.

## 3. Choices to make deliberately

| Choice | Workshop's sample choice | When to choose differently |
| --- | --- | --- |
| Strategy | All at once, in place (one small project) | Several projects or a large app: slice it, the harness's default |
| `System.Web` | Direct migration to ASP.NET Core APIs; no System.Web adapters | Adapters can bridge a large app during an incremental move |
| Data access | Migrate to EF Core | Keep EF6 only with a reason; EF6 runs on modern .NET but is a separate library with separate behaviour |
| Unsupported APIs | Fix inline; no placeholders left behind | Never leave a `NotImplementedException` path: it fails the gates |
| Nullable reference types | Leave off; a separate cleanup | Turn on in its own change, so behaviour and annotations aren't mixed |

Moving EF6 to EF Core means rewriting the data code, not changing a package reference: the context's
configuration, the initializer, queries that relied on EF6 behaviour, and lazy loading.

## 4. The API map

| MVC 5 / EF6 / .NET Framework | ASP.NET Core | Azure Functions, isolated worker (harness guidance) |
| --- | --- | --- |
| Controller creates `new ApplicationDbContext()` and overrides `Dispose` | Context registered with `AddDbContext` and passed to the constructor (dependency injection) | Same: register in `Program.cs`, inject into the function class |
| `HttpNotFound()` | `NotFound()` | `NotFound()` (ASP.NET Core integration) or a 404 `HttpResponseData` |
| `new HttpStatusCodeResult(HttpStatusCode.BadRequest)` | `BadRequest()` | `BadRequest()` |
| `[Bind(Include = "A,B")]` | `[Bind("A,B")]`, or copy the editable fields onto the stored entity | Bind a request type with only the editable fields |
| `HttpContext.Request.UserAgent` | `Request.Headers.UserAgent` | `req.Headers.UserAgent` with ASP.NET Core integration (`HttpRequest`); from `HttpRequestData`, read the `User-Agent` header |
| `RouteConfig.MapRoute("{controller}/{action}/{id}")` | `MapControllerRoute(...)` or attribute routes | `[HttpTrigger(..., Route = "books/{id:int}")]`, under the host's `/api` prefix by default |
| `[ValidateAntiForgeryToken]` | Keep it: same attribute, same protection | No antiforgery: a JSON API is protected by its auth level or identity instead. That's a behaviour change: record it as a ledger decision |
| Razor views, `ViewBag` | Razor views carry over with small changes | Functions return data; who renders the page is a slice design decision, written into the spec |
| Synchronous EF calls (`ToList`, `Find`, `SaveChanges`) | Async (`ToListAsync`, `FindAsync`, `SaveChangesAsync`) | Async |
| `Database.SetInitializer(new DropCreateDatabaseIfModelChanges<...>())` in `Global.asax` | `EnsureCreated` for a disposable demo database only; migrations otherwise | Migrations; never create or drop schema on a function's cold start |
| `Web.config` `connectionStrings` | `appsettings.json` `ConnectionStrings`, or environment | App setting `ConnectionStrings__Name`, or a Key Vault reference |

The workshop's reference controller (`examples/modernized/src/BookCatalog.Web/Controllers/BooksController.cs`)
shows the ASP.NET Core column in one small file.

## 5. Behaviour every such migration must keep

The workshop's behaviour contract, generalized. Each line is a ledger rule to carry and a spec case to replay:

- **Filtering and order**: lists show the same records in the same order (e.g. active books only, by title).
- **Validation**: the same inputs are refused, with the same visible outcome (the form shown again with errors).
- **Antiforgery**: a forged or token-less POST is still refused. The legacy MVC app answers **500**, not 400
  (seen when recording BookCatalog on windows-latest, M7): a quirk to record, not to silently "fix".
- **Missing records**: a missing id still gets a 404.
- **Persistence**: a saved edit survives an app restart; the app doesn't reseed or erase data on start.
- **Fields an edit must not touch**: an edit form must not overwrite a creation date (or any field it doesn't
  show) with a form value. Copy only the editable fields onto the stored record.
- **Time semantics**: `DateTime.Now` (local time) stays local unless a ledger decision changes it; on a Linux host
  in Azure, local time is UTC unless the time zone is set, which is itself a behaviour change to decide.

## 6. Data

- **Reseeding a demo database is not a data migration.** The workshop rebuilds disposable demo data; a real app
  needs its own preservation, backup and migration requirements: in the harness, a data pipeline and its
  reconciliation (`afs-data-pipeline`).
- **Never touch the original database** while migrating; the target gets its own.
- **`EnsureCreated` can't update an existing schema**, and deleting a database belongs in no startup path.
- **Don't change the production provider to make a portable test pass.** Tests on SQLite don't show SQL Server
  behaviour; they're evidence about HTTP and forms only.

## 7. Moving to Linux and Azure

- **LocalDB doesn't move.** The cloud app needs its own database (Azure SQL) and a connection that works there; a
  LocalDB connection string is a finding to resolve, not a setting to copy.
- **Secrets go to Key Vault; the app reaches it and the database with a managed identity**, which needs its own
  permission on each. (The workshop's target was App Service on Linux; a Functions app uses the same pieces.)
- **Linux is case-sensitive and uses `/`.** File paths, view names and embedded resources that worked on Windows
  by case-insensitive luck fail on Linux; so do hard-coded `\` separators.
- **Windows-only APIs** (registry, `System.Drawing` on non-Windows, Windows authentication, COM, event log) need a
  replacement or a ledger decision.
- **Planning a deployment doesn't authorize one.** Resource creation, sign-in and costs need their own approval.

## 8. What a check proves, and what it doesn't

| Check | Shows | Doesn't show |
| --- | --- | --- |
| Reading source and docs | Intent and structure | That anything runs |
| Tests on SQLite or in memory | HTTP, forms, validation logic | SQL Server behaviour |
| Recordings from the legacy app on Windows (ADR-0104), replayed on the target (ADR-0105) | The target answers as the legacy app did, for the recorded exchanges | Exchanges nobody recorded |
| Integration against a real SQL Server | Queries, constraints, persistence | Azure identity and networking |
| Infrastructure templates that compile | Syntax and types | Quota, permissions, a working deployment |

A test run that exits 0 with no tests executed is not a pass: check the executed-test count.
