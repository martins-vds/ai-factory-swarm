using System.Data.Entity;

namespace Pantry.Web.Models
{
    public class PantryContext : DbContext
    {
        public PantryContext() : base("PantryContext") { }

        public DbSet<Item> Items { get; set; }
        public virtual DbSet<Shelf> Shelves { get; set; }
    }

    public class Item { public int Id { get; set; } public string Name { get; set; } public int ShelfId { get; set; } }
    public class Shelf { public int Id { get; set; } public string Label { get; set; } }

    // Not a context: a DbSet-looking property here is not a table.
    public class ItemReport { public System.Collections.Generic.List<Item> Items { get; set; } }
}
