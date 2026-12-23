using Farnaut.Models;
using Farnaut.Services;

namespace Farnaut.Endpoints;

public static class ShellEndpoints
{
    public static void MapShellEndpoints(this WebApplication app)
    {
        app.MapGet("/v1/shell/terminal", TerminalEndpoint.Connect);
        app.MapPost("/v1/shell/session", async (SessionCommand req, ShellSessions sessions, CancellationToken aborted) =>
        {
            try { return Results.Ok(await sessions.ExecuteAsync(req, aborted)); }
            catch (UnauthorizedAccessException ex) { return Results.Json(new ApiError(ex.Message), statusCode: 403); }
            catch (ArgumentException ex) { return Results.BadRequest(new ApiError(ex.Message)); }
            catch (InvalidOperationException ex) { return Results.Conflict(new ApiError(ex.Message)); }
            catch (Exception ex) when (ex is IOException or System.ComponentModel.Win32Exception)
            {
                return Results.Json(new ApiError("PowerShell session unavailable. Check state before retrying."), statusCode: 503);
            }
        });
        // ── Execute shell command ─────────────────────
        app.MapPost("/v1/shell/exec", async (
            ShellExecRequest req,
            ShellService shell, CancellationToken aborted) =>
        {
            try
            {
                var result = await shell.ExecuteAsync(req, aborted);
                return Results.Ok(result);
            }
            catch (UnauthorizedAccessException ex)
            {
                return Results.Json(
                    new ApiError(ex.Message), statusCode: 403);
            }
            catch (DirectoryNotFoundException ex)
            {
                return Results.NotFound(new ApiError(ex.Message));
            }
            catch (ArgumentException ex)
            {
                return Results.BadRequest(new ApiError(ex.Message));
            }
            catch (Exception ex) when (!aborted.IsCancellationRequested)
            {
                return Results.Json(
                    new ApiError(ex.Message), statusCode: 500);
            }
        });
    }
}
