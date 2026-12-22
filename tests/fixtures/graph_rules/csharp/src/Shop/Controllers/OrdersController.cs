using System.Linq;
using System.Web.Mvc;
using Shop.Data;

namespace Shop.Controllers
{
    public class OrdersController : Controller
    {
        private readonly ShopContext db = new ShopContext();

        public ActionResult Index()
        {
            var open = db.Orders.Where(o => o.Open).ToList();
            return View(open);
        }

        [HttpPost]
        public ActionResult Create(Order order)
        {
            db.Orders.Add(order);
            db.SaveChanges();
            return RedirectToAction("Index");
        }

        public ActionResult Audit()
        {
            // "db.Customers.Remove(x)" in a comment is not a write
            return View();
        }
    }
}
