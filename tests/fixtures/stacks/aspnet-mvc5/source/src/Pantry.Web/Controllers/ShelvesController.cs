using System.Linq;
using System.Web.Mvc;
using Pantry.Web.Models;

namespace Pantry.Web.Controllers
{
    public class ShelvesController : Controller
    {
        private readonly PantryContext db = new PantryContext();

        public ViewResult Index()
        {
            var text = "db.Items.Add(x)";
            return View(db.Shelves.ToList());
        }

        [ActionName("All")]
        public ActionResult ListAll()
        {
            return Json(db.Shelves.Select(s => s.Label).ToList(), JsonRequestBehavior.AllowGet);
        }
    }
}
