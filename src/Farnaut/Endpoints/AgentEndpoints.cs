using Farnaut.Models;
using Farnaut.Services;

namespace Farnaut.Endpoints;

public static class AgentEndpoints
{
    private sealed record TaskRequest(string Action, string Session);

    private static IResult TaskLimit() => Results.Json(
        new ApiError("Too many active tasks. Finish a task or clear stale indicators in the Windows tray."), statusCode: 429);

    // A session-aware controller can start with the first operation in the same round trip.
    // Pairing, health probes, context assembly and status reads never mark the agent active.
    internal static async Task TrackTask(HttpContext ctx, RequestDelegate next)
    {
        var path = ctx.Request.Path;
        var headers = ctx.Request.Headers;
        bool track = headers.TryGetValue("X-Farnaut-Task", out var id) || headers.TryGetValue("X-Clawdos-Task", out id);
        if ((track || headers.ContainsKey("X-Farnaut-Note")) &&
            (path.StartsWithSegments("/v1/input") || path.StartsWithSegments("/v1/window") ||
             path.StartsWithSegments("/v1/screen") || path.StartsWithSegments("/v1/shell") ||
             path.StartsWithSegments("/v1/fs") || path.StartsWithSegments("/v1/agent/observe") || path == "/v1/agent/wait"))
        {
            if (track && (id.Count != 1 || !AgentTasks.Valid(id[0])))
            {
                await Results.BadRequest(new ApiError("Invalid task session.")).ExecuteAsync(ctx);
                return;
            }
            var tasks = ctx.RequestServices.GetRequiredService<AgentTasks>();
            var note = headers["X-Farnaut-Note"].ToString();
            if (!track) tasks.AppendNote(note);
            else if (tasks.Update(id[0]!, "start", note) == null)
            {
                await TaskLimit().ExecuteAsync(ctx);
                return;
            }
        }
        await next(ctx);
    }

    public static void MapAgentEndpoints(this WebApplication app)
    {
        app.MapPost("/v1/agent/task", (TaskRequest req, AgentTasks tasks, HttpRequest request) =>
        {
            if (!AgentTasks.Valid(req.Session) || req.Action is not ("start" or "status" or "done"))
                return Results.BadRequest(new ApiError("Use start, status or done and a lowercase SHA-256 session ID."));
            var state = tasks.Update(req.Session, req.Action, request.Headers["X-Farnaut-Note"].ToString());
            return state == null ? TaskLimit() : Results.Ok(state);
        });
        app.MapGet("/v1/agent/context", (HttpResponse response, DesktopControl control) =>
        {
            response.Headers.CacheControl = "no-store";
            return Results.Ok(new { ctx = DesktopContext.Read(control) });
        });
        app.MapGet("/v1/agent/stats", (AgentMetrics metrics) => Results.Ok(metrics.Snapshot()));
        app.MapGet("/v1/agent/observe", (AutomationService ui, VisualService visual, string? find, int? limit, CancellationToken token) =>
            Observe(new(Find: find, Limit: limit ?? 16), ui, visual, token));
        app.MapPost("/v1/agent/observe", Observe);
        // Older hosts ignore unknown JSON properties. A separate route prevents
        // a request for one window from silently reading another on those hosts.
        app.MapPost("/v1/agent/observe/window", (Observation req, AutomationService ui, VisualService visual, CancellationToken token) =>
            req.Hwnd == null ? Task.FromResult<IResult>(Results.BadRequest(new ApiError("Window handle required.")))
                : Observe(req, ui, visual, token));
        app.MapGet("/v1/agent/wait", async (AutomationService ui, string? control, bool? stable, bool? gone,
            int? timeoutMs, CancellationToken token) =>
        {
            if (!ValidFilter(control) || (control != null) == (stable == true) || timeoutMs is < 100 or > 30000 ||
                (gone == true && control == null))
                return Results.BadRequest(new ApiError("Wait for one control or stable UI for up to 30 seconds."));
            try
            {
                var result = await ui.WaitAsync(control, timeoutMs ?? 10000, token, gone == true);
                return result == null ? Results.Json(new ApiError("UI wait timed out."), statusCode: 408) : Results.Ok(result);
            }
            catch (Exception ex) when (Handled(ex)) { return Failure(ex); }
        });
    }

    private static async Task<IResult> Observe(Observation req, AutomationService ui, VisualService visual, CancellationToken token)
    {
        if (req.Hwnd != null && (req.Mode != "text" || req.Hwnd.Length is < 3 or > 18))
            return Results.BadRequest(new ApiError("Use a window handle from farnaut windows with text observation."));
        if (req.Limit is < 1 or > 40 || !ValidFilter(req.Find) || req.Session is { Length: > 128 or 0 } ||
            req.Since is { Length: > 64 })
            return Results.BadRequest(new ApiError("Use 1..40 results, a nonempty filter and a short session ID."));
        try
        {
            if (req.Mode is "visual" or "ocr") return Results.Ok(await visual.VisualAsync(req, token));
            if (req.Mode is not ("text" or "layout") || req.Target != null || req.Area != null)
                return Results.BadRequest(new ApiError("Choose text, layout, visual or ocr with matching options."));
            var view = await ui.ObserveAsync(req, token);
            return Results.Ok(req.Mode == "layout" ? visual.Layout(view, req.MaxSide ?? 768) : view.Result);
        }
        catch (Exception ex) when (req.Mode == "ocr" && ex is NotSupportedException or System.Runtime.InteropServices.COMException)
        {
            return Results.Json(new { ok = false, code = "ocrUnavailable", error = "Check Windows OCR language support." }, statusCode: 503);
        }
        catch (Exception ex) when (Handled(ex)) { return Failure(ex); }
    }

    private static bool Handled(Exception ex) => ex is InvalidOperationException or TimeoutException or ArgumentException ||
        AutomationService.ProviderError(ex);
    private static IResult Failure(Exception ex) => ex switch
    {
        TimeoutException => Results.Json(new { ok = false, error = "UI Automation timed out.", code = "uiaTimeout" }, statusCode: 504),
        ArgumentException => Results.BadRequest(new ApiError(ex.Message)),
        _ => Results.Conflict(new ApiError("UI unavailable, stale or changed. Check focus and observe --full again."))
    };
    private static bool ValidFilter(string? find) => find == null ||
        (!string.IsNullOrWhiteSpace(find) && find.Length <= 128);
}
