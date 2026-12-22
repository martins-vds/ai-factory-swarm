using System.Data.Entity;

namespace Shop.Data
{
    // A generic EF context: one DbSet per table (a fixture written for the rule-pack engine, ADR-0101).
    public class ShopContext : DbContext
    {
        public DbSet<Order> Orders { get; set; }
        public DbSet<Customer> Customers { get; set; }
    }
}
