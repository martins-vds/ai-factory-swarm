using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Azure.Functions.Worker;

namespace Garage.Functions;

// Written for the azure-functions rule pack's fixtures (ADR-0101): isolated-worker HTTP triggers.
public class VehicleFunctions
{
    [Function("ListVehicles")]
    public IActionResult List([HttpTrigger(AuthorizationLevel.Anonymous, "get", Route = "vehicles")] HttpRequest req)
        => new OkResult();

    [Function("GetVehicle")]
    public IActionResult Get(
        [HttpTrigger(AuthorizationLevel.Function, "get", "head", Route = "vehicles/{id:int}")] HttpRequest req, int id)
        => new OkResult();

    [Function("AddVehicle")]
    public IActionResult Add([HttpTrigger(AuthorizationLevel.Function, "post")] HttpRequest req)
        => new OkResult();

    [Function("Proxy")]
    public IActionResult Proxy([HttpTrigger(AuthorizationLevel.Admin, Route = "proxy/{*rest}")] HttpRequest req, string rest)
        => new OkResult();

    [Function("Ping")]
    public IActionResult Ping([HttpTrigger(AuthorizationLevel.Anonymous)] HttpRequest req) => new OkResult();

    // A timer, not HTTP: no endpoint.
    [Function("Nightly")]
    public void Nightly([TimerTrigger("0 0 2 * * *")] TimerInfo timer) { }

    // Not a function: an HttpTrigger-looking string in a comment, "[HttpTrigger(..., \"delete\")]".
    public IActionResult Helper(HttpRequest req) => new OkResult();
}
