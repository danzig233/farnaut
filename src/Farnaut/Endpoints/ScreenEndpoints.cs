using Farnaut.Models;
using Farnaut.Services;

namespace Farnaut.Endpoints;

public static class ScreenEndpoints
{
    public static void MapScreenEndpoints(this WebApplication app)
    {
        // Distinct paths prevent older Windows builds from silently returning the entire screen.
        foreach (var region in new[] { false, true })
        {
            var prefix = region ? "/v1/screen/region" : "/v1/screen";
            app.MapGet(prefix + "/stream", (HttpContext ctx, ScreenVideoService video,
                [AsParameters] CaptureArea area, int? fps, int? seconds, int? quality, int? maxSide) =>
            {
                var target = area.Resolve(Desktop.Displays(false), region);
                if (target == null) return Task.FromResult<IResult>(BadArea());
                return video.StreamAsync(ctx, target.Value.Monitor, target.Value.Bounds, fps, seconds, quality, maxSide);
            });

            app.MapGet(prefix + "/capture", (HttpResponse response, ScreenCaptureService capture,
                [AsParameters] CaptureArea area, string? format, int? quality, int? maxSide) =>
            {
                var fmt = format?.ToLowerInvariant() ?? "png";
                if (fmt is not ("jpg" or "jpeg" or "png") || quality is < 1 or > 100 ||
                    (fmt == "png" && quality != null) || maxSide is < 64 or > 16384)
                    return Results.BadRequest(new ApiError("Use PNG or JPEG (quality 1..100), maxSide 64..16384."));
                var target = area.Resolve(Desktop.Displays(), region);
                if (target == null) return BadArea();
                var display = target.Value.Bounds;
                var shot = Environment.UserInteractive ? capture.Snapshot(target.Value.Monitor, display, fmt, quality, maxSide) : null;
                if (shot == null)
                    return Results.Json(new ApiError("No desktop available. Check the logged-in session."), statusCode: 503);
                response.Headers.CacheControl = "no-store";
                response.Headers["X-Desktop-X"] = display.X.ToString();
                response.Headers["X-Desktop-Y"] = display.Y.ToString();
                response.Headers["X-Desktop-Width"] = display.Width.ToString();
                response.Headers["X-Desktop-Height"] = display.Height.ToString();
                response.Headers["X-Image-Width"] = shot.Value.Size.Width.ToString();
                response.Headers["X-Image-Height"] = shot.Value.Size.Height.ToString();
                response.Headers["X-Frame-Id"] = shot.Value.Frame;
                return Results.File(shot.Value.Bytes, fmt == "png" ? "image/png" : "image/jpeg");
            });
        }
    }

    private static IResult BadArea() => Results.BadRequest(new ApiError(
        "Choose a monitor or a region entirely inside one monitor. Check farnaut info."));
}
