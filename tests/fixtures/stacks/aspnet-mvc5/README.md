# Golden fixtures: aspnet-mvc5

Small code in `source/` that the `aspnet-mvc5` rule pack must understand, and the nodes and edges it must produce in `expected.yaml` (ADR-0101). The code is written for these fixtures, or cut from a source whose license allows it: never from private customer code.

## Cases

`source/src/Pantry.Web` is a small MVC 5 + EF6 app written for these fixtures:

- `PantryContext`: two `DbSet`s, one `virtual`; `ItemReport`'s `List<Item>` is no table.
- `ItemsController`: `Index` (the default route's action: `/`, `/Items`), `Details(int id)` (`/{id}`), `Create` GET
  and `[HttpPost]` (an explicit write), `Rename` (`[HttpPost]` with an `id`: a tracked write, read then
  `SaveChanges`), `DeleteConfirmed` (`[HttpPost, ActionName("Delete")]` in one list), `Expiring` (a named view), a
  private `Helper` (no endpoint), and a `Remove` in a comment (no write).
- `ShelvesController`: `ViewResult Index`, `[ActionName("All")] ListAll` (no `id`), and an `Add` in a string (no write).
- `RouteConfig`: the Default route, and a custom `soon/{days}` route the rules can't read: its ask rule's answer is
  recorded in `resolutions.yaml` (written for the test, not asked), and the check replays it.
- `obj/Debug/Generated.cs`: skipped.

The gap report that started this pack: the M7 stand-in's source graph had code but no entry points
(martins-vds/ai-factory-dotnet-target#7).
