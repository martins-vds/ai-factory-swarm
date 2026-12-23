using System.Web.Mvc;
using System.Web.Routing;

namespace Pantry.Web
{
    // Written for the aspnet-mvc5 rule pack's fixtures (ADR-0101): the conventional MVC 5 route, plus one custom
    // route the rules can't read, which an ask rule sends to a model.
    public class RouteConfig
    {
        public static void RegisterRoutes(RouteCollection routes)
        {
            routes.IgnoreRoute("{resource}.axd/{*pathInfo}");

            routes.MapRoute(
                name: "Expiring",
                url: "soon/{days}",
                defaults: new { controller = "Items", action = "Expiring" }
            );

            routes.MapRoute(
                name: "Default",
                url: "{controller}/{action}/{id}",
                defaults: new { controller = "Items", action = "Index", id = UrlParameter.Optional }
            );
        }
    }
}
