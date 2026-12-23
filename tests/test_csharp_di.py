"""csharp-di: constructor and primary-constructor injection become `calls` edges, so an endpoint reaches the
table its injected service reads (M7, stand-in BCR-102)."""
import pathlib
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_graph      # noqa: E402
import enrich_graph     # noqa: E402

FUNCTIONS = """using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Azure.Functions.Worker;
using Microsoft.Extensions.Logging;

namespace Shop.Functions;

public interface IOrderReader { Task<List<Shop.Data.Order>> OpenOrders(); }

public class OrdersFunctions(Shop.Data.OrderService orders, ILogger<OrdersFunctions> log)
{
    [Function("ListOrders")]
    public async Task<IActionResult> List([HttpTrigger(AuthorizationLevel.Function, "get", Route = "orders")] HttpRequest req)
        => new OkObjectResult(await orders.OpenOrders());
}

public class CustomersFunctions
{
    private readonly IOrderReader _reader;
    public CustomersFunctions(IOrderReader reader) { _reader = reader; }

    [Function("OpenForCustomer")]
    public async Task<IActionResult> Open([HttpTrigger(AuthorizationLevel.Function, "get", Route = "customers/open")] HttpRequest req)
        => new OkObjectResult(await this._reader.OpenOrders());
}
"""


class CsharpDi(unittest.TestCase):
    def repo(self, di_line=""):
        d = pathlib.Path(tempfile.mkdtemp())
        src = d / "src/Shop.Data"
        src.mkdir(parents=True)
        db = (ROOT / "tests/fixtures/stacks/efcore/source/src/Shop.Data/ShopDb.cs").read_text()
        (src / "ShopDb.cs").write_text(db.replace("public class OrderService(ShopDb db)",
                                                  "public class OrderService(ShopDb db) : Shop.Functions.IOrderReader"))
        shutil.copy(ROOT / "tests/fixtures/stacks/efcore/source/src/Shop.Data/Shop.Data.csproj", src)
        fn = d / "src/Shop.Functions"
        fn.mkdir()
        (fn / "Shop.Functions.csproj").write_text('<Project Sdk="Azure.Functions.Sdk/1.1.0" />\n')
        (fn / "OrdersFunctions.cs").write_text(FUNCTIONS)
        return d

    def graph(self, d, enrichers):
        g = enrich_graph.Graph({"nodes": [], "edges": []})
        for name in enrichers:
            enrich_graph.run_enricher(g, d, name)
        nodes = list(g.nodes.values())
        return g, nodes, {n["id"]: n for n in nodes}

    def path(self, nodes, edges, by_id, route):
        ep = next(n for n in nodes if n["type"] == "endpoint" and route in n["name"])
        return check_graph.data_path(ep["name"], nodes, edges, by_id)

    def test_an_endpoint_reaches_the_table_through_an_injected_service(self):
        d = self.repo()
        g, nodes, by_id = self.graph(d, ["azure-functions", "efcore"])
        self.assertIn("NO PATH", self.path(nodes, g.doc["edges"], by_id, "/orders"))     # the BCR-102 gap
        g, nodes, by_id = self.graph(d, ["azure-functions", "efcore", "csharp-di"])
        found = self.path(nodes, g.doc["edges"], by_id, "/orders")
        self.assertNotIn("NO PATH", found)
        self.assertIn("OrdersFunctions.List", found)
        self.assertIn("OrderService.OpenOrders", found)

    def test_a_constructor_injected_interface_reaches_its_implementation(self):
        d = self.repo()
        g, nodes, by_id = self.graph(d, ["azure-functions", "efcore", "csharp-di"])
        found = self.path(nodes, g.doc["edges"], by_id, "/customers/open")
        self.assertNotIn("NO PATH", found)
        self.assertIn("OrderService.OpenOrders", found)

    def test_framework_types_and_strings_add_nothing(self):
        d = self.repo()
        g, nodes, by_id = self.graph(d, ["csharp-di"])
        calls = [e for e in g.doc["edges"] if e["type"] == "calls"]
        self.assertEqual(sorted((by_id[e["source"]]["name"], by_id[e["target"]]["name"]) for e in calls),
                         [("CustomersFunctions.Open", "OrderService.OpenOrders"),
                          ("OrdersFunctions.List", "OrderService.OpenOrders")])


if __name__ == "__main__":
    unittest.main()
