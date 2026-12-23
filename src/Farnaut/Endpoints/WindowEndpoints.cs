using Farnaut.Models;
using Farnaut.Services;

namespace Farnaut.Endpoints;

public static class WindowEndpoints
{
    public static void MapWindowEndpoints(this WebApplication app)
    {
        app.MapGet("/v1/window/list", (WindowManagementService wm) => wm.ListWindows());
        app.MapPost("/v1/window/focus", async (FocusRequest req, WindowManagementService wm,
            InputInjectionService input, CancellationToken token) =>
        {
            if (string.IsNullOrWhiteSpace(req.TitleContains) && string.IsNullOrWhiteSpace(req.ProcessName)
                && string.IsNullOrWhiteSpace(req.Hwnd))
                return Results.BadRequest(new ApiError("Provide hwnd, titleContains or processName."));
            await input.Gate.WaitAsync(token);
            try
            {
                input.Control.Begin();
                WindowInfo? window;
                try { input.Control.Mark("focus"); window = wm.FocusWindow(req); }
                finally { input.Control.End(); }
                if (window == null) return Results.NotFound(new ApiError("No matching window found."));
                return Results.Ok(new { ok = true, window.Hwnd, window.Title });
            }
            catch (InvalidOperationException ex) { return Results.Conflict(new ApiError(ex.Message)); }
            finally { input.Gate.Release(); }
        });
    }
}
