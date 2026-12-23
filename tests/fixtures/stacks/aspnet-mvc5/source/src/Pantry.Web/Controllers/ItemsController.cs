using System.Linq;
using System.Web.Mvc;
using Pantry.Web.Models;

namespace Pantry.Web.Controllers
{
    public class ItemsController : Controller
    {
        private readonly PantryContext db = new PantryContext();

        public ActionResult Index()
        {
            return View(db.Items.OrderBy(i => i.Name).ToList());
        }

        public ActionResult Details(int id)
        {
            var item = db.Items.Find(id);
            if (item == null) { return HttpNotFound(); }
            return View(item);
        }

        public ActionResult Create()
        {
            return View();
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public ActionResult Create(Item item)
        {
            db.Items.Add(item);
            db.SaveChanges();
            return RedirectToAction("Index");
        }

        [HttpPost]
        public ActionResult Rename(int id, string name)
        {
            // a tracked change: read, then SaveChanges, with no Add or Remove
            var item = db.Items.FirstOrDefault(i => i.Id == id);
            item.Name = name;
            db.SaveChanges();
            return RedirectToAction("Details", new { id });
        }

        [HttpPost, ActionName("Delete")]
        [ValidateAntiForgeryToken]
        public ActionResult DeleteConfirmed(int id)
        {
            var item = db.Items.Find(id);
            db.Items.Remove(item);
            db.SaveChanges();
            return RedirectToAction("Index");
        }

        public ActionResult Expiring(int days)
        {
            // "db.Shelves.Remove(x)" in a comment is not a write
            return View("Soon", db.Items.Where(i => i.ShelfId > days).ToList());
        }

        private ActionResult Helper()
        {
            return View();
        }
    }
}
