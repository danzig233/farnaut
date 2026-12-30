using System.ComponentModel;
using System.Net.WebSockets;
using System.Text.Json;
using Farnaut.Configuration;
using Farnaut.Models;
using Farnaut.Native;
using Farnaut.Services;

namespace Farnaut.Endpoints;

internal static class TerminalEndpoint
{
    private static readonly SemaphoreSlim Slots = new(4);
    private record Resize(int Cols, int Rows);

    public static async Task<IResult> Connect(HttpContext ctx, FarnautConfig config, ShellService commands,
        IHostApplicationLifetime lifetime, string? shell, int? cols, int? rows, string? workingDir)
    {
        if (!config.EnableTerminal || !Environment.UserInteractive)
            return Results.Json(new ApiError("Start the desktop host with --terminal."), statusCode: 403);
        if (!OperatingSystem.IsWindowsVersionAtLeast(10, 0, 17763))
            return Results.Json(new ApiError("ConPTY needs Windows 10 version 1809 or later."), statusCode: 501);
        if (!ctx.WebSockets.IsWebSocketRequest)
            return Results.BadRequest(new ApiError("WebSocket upgrade required."));
        shell ??= "powershell";
        if (shell is not ("powershell" or "pwsh" or "cmd"))
            return Results.BadRequest(new ApiError("Choose powershell, pwsh or cmd."));
        if (!Slots.Wait(0)) return Results.StatusCode(429);
        try
        {
            commands.CheckCommand(shell);
            using var terminal = new PseudoConsole(shell, commands.WorkingDirectory(workingDir), cols ?? 100, rows ?? 30);
            using var socket = await ctx.WebSockets.AcceptWebSocketAsync();
            using var stop = CancellationTokenSource.CreateLinkedTokenSource(ctx.RequestAborted, lifetime.ApplicationStopping);
            await Run(socket, terminal, stop);
            return Results.Empty;
        }
        catch (UnauthorizedAccessException ex) when (!ctx.Response.HasStarted)
        {
            return Results.Json(new ApiError(ex.Message), statusCode: 403);
        }
        catch (Exception ex) when (!ctx.Response.HasStarted && ex is ArgumentException or Win32Exception or DirectoryNotFoundException)
        {
            return Results.BadRequest(new ApiError(ex.Message));
        }
        finally { Slots.Release(); }
    }

    private static async Task Run(WebSocket socket, PseudoConsole terminal, CancellationTokenSource stop)
    {
        var exited = terminal.Process.WaitForExitAsync(stop.Token);
        var output = ForwardOutput(socket, terminal, stop.Token);
        var input = ForwardInput(socket, terminal, stop.Token);
        try
        {
            var first = await Task.WhenAny(exited, input, output);
            await first;
            if (first == output)
            {
                // ConPTY may report EOF before the process exit callback runs.
                // Give the exit code a chance to arrive, still honoring disconnects.
                stop.CancelAfter(TimeSpan.FromSeconds(2));
                first = await Task.WhenAny(exited, input);
                await first;
            }
            if (first == exited)
            {
                // Finish delivering VT output before reporting the shell's exit code.
                stop.CancelAfter(TimeSpan.FromSeconds(10));
                terminal.Close();
                await output;
                var result = JsonSerializer.SerializeToUtf8Bytes(new { exitCode = terminal.Process.ExitCode });
                await socket.SendAsync(result, WebSocketMessageType.Text, true, stop.Token);
                await socket.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "Shell exited", stop.Token);
                // Canceling a pending receive aborts the socket and can discard the
                // last frames. Give the peer time to acknowledge the close first.
                stop.CancelAfter(TimeSpan.FromSeconds(2));
                await input;
            }
            else if (socket.State == WebSocketState.CloseReceived)
            {
                await socket.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "Disconnected", stop.Token);
            }
        }
        catch (Exception ex) when (ex is ArgumentException or JsonException)
        {
            socket.Abort();
        }
        catch (Exception ex) when (ex is OperationCanceledException or WebSocketException or IOException) { }
        finally
        {
            stop.Cancel();
            if (!terminal.Process.HasExited)
            {
                try { terminal.Process.Kill(entireProcessTree: true); }
                catch (Exception ex) when (ex is InvalidOperationException or Win32Exception) { }
            }
            terminal.Close();
            try { await Task.WhenAll(input, output, exited); }
            catch (Exception) when (stop.IsCancellationRequested) { }
        }
    }

    private static async Task ForwardOutput(WebSocket socket, PseudoConsole terminal, CancellationToken token)
    {
        var buffer = new byte[16384];
        try
        {
            int n;
            while ((n = await terminal.Output.ReadAsync(buffer, token)) > 0)
                await socket.SendAsync(buffer.AsMemory(0, n), WebSocketMessageType.Binary, true, token);
        }
        finally { terminal.Output.Dispose(); }
    }

    private static async Task ForwardInput(WebSocket socket, PseudoConsole terminal, CancellationToken token)
    {
        var buffer = new byte[8192];
        while (true)
        {
            var frame = await socket.ReceiveAsync(buffer.AsMemory(), token);
            if (frame.MessageType == WebSocketMessageType.Close) return;
            if (frame.MessageType == WebSocketMessageType.Binary)
            {
                await terminal.Input.WriteAsync(buffer.AsMemory(0, frame.Count), token);
                continue;
            }
            if (!frame.EndOfMessage || frame.Count > 256)
                throw new ArgumentException("Invalid resize frame.");
            var resize = JsonSerializer.Deserialize<Resize>(buffer.AsSpan(0, frame.Count), JsonSerializerOptions.Web)
                ?? throw new ArgumentException("Missing terminal size.");
            terminal.Resize(resize.Cols, resize.Rows);
        }
    }
}
