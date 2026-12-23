using Microsoft.EntityFrameworkCore;

namespace Shop.Data;

// Written for the efcore rule pack's fixtures (ADR-0101).
public class ShopDb(DbContextOptions<ShopDb> options) : DbContext(options)
{
    public DbSet<Order> Orders => Set<Order>();
    public DbSet<Customer> Customers { get; set; } = null!;
    public DbSet<AuditEntry> Audit { get; set; } = null!;
}

public record Order(int Id, int CustomerId, bool Open);
public record Customer(int Id, string Name);
public record AuditEntry(int Id, string Text);

public class OrderService(ShopDb db)
{
    public Task<List<Order>> OpenOrders() => db.Orders.Where(o => o.Open).ToListAsync();

    public async Task Place(Order order)
    {
        await db.Orders.AddAsync(order);
        await db.SaveChangesAsync();
    }

    public async Task Rename(int id, string name)
    {
        var c = await db.Customers.FindAsync(id);       // tracked: changed and saved
        await db.SaveChangesAsync();
    }

    public Task<int> Purge() => db.Audit.Where(a => a.Text == "").ExecuteDeleteAsync();

    public Task<Customer?> ByName(string name) => db.Set<Customer>().FirstOrDefaultAsync(c => c.Name == name);

    public string Note() => "db.Customers.Remove(x)";   // a string, not a write
}
