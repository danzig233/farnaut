using System.Security.Cryptography;
using System.Text;
using Farnaut.Configuration;
using Farnaut.Models;

namespace Farnaut.Middleware;

public sealed class ApiKeyAuthMiddleware(RequestDelegate next, FarnautConfig config)
{
    private readonly byte[] _key = Encoding.UTF8.GetBytes(config.ApiKey);

    public async Task InvokeAsync(HttpContext ctx)
    {
        if (ctx.Request.Path == "/v1/health")
        {
            await next(ctx);
            return;
        }
        var values = ctx.Request.Headers["X-Api-Key"];
        if (_key.Length == 0 || values.Count != 1 ||
            !CryptographicOperations.FixedTimeEquals(_key, Encoding.UTF8.GetBytes(values[0] ?? "")))
        {
            ctx.Response.StatusCode = StatusCodes.Status401Unauthorized;
            await ctx.Response.WriteAsJsonAsync(new ApiError("Invalid or missing X-Api-Key"));
            return;
        }
        await next(ctx);
    }
}
