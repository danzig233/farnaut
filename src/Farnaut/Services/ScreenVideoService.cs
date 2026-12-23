using System.Diagnostics;
using System.Text;
using Farnaut.Models;

namespace Farnaut.Services;

// Both preview and recording consume this authenticated multipart JPEG stream.
// No desktop frames are written to disk on the Windows host.
public sealed class ScreenVideoService(ScreenCaptureService capture, IHostApplicationLifetime lifetime, AgentMetrics metrics)
{
    private readonly HashSet<CancellationTokenSource> _sessions = [];

    public int ActiveCount { get { lock (_sessions) return _sessions.Count; } }

    public void StopAll()
    {
        lock (_sessions)
            foreach (var session in _sessions.ToArray()) session.Cancel();
    }

    public async Task<IResult> StreamAsync(HttpContext ctx, DisplayInfo monitor, DisplayInfo display, int? fps,
        int? seconds, int? quality, int? maxSide)
    {
        if (quality is < 1 or > 100 || maxSide is < 64 or > 1920)
            return Results.BadRequest(new ApiError("Use quality 1..100 and maxSide 64..1920."));
        if (fps is < 1 or > 15 || seconds is < 1 or > 300)
            return Results.BadRequest(new ApiError("Use 1..15 fps and 1..300 seconds for a recording."));
        if (!Environment.UserInteractive)
            return Results.Json(new ApiError("Video requires a signed-in Windows desktop."), statusCode: 503);

        using var session = CancellationTokenSource.CreateLinkedTokenSource(ctx.RequestAborted, lifetime.ApplicationStopping);
        lock (_sessions)
        {
            if (_sessions.Count >= 2)
                return Results.Json(new ApiError("Two video streams are already active."), statusCode: 429);
            _sessions.Add(session);
        }
        try
        {
            // Even dimensions are required for H.264 with 4:2:0 chroma.
            var size = display.Fit(maxSide ?? 1920, video: true);
            var response = ctx.Response;
            // v0.6 clients require their original literal multipart boundary.
            var boundary = ctx.Request.Headers.ContainsKey("X-Farnaut-Context") ||
                ctx.Request.Headers.ContainsKey("X-Farnaut-Task") ? "farnaut-frame" : "clawdos-frame";
            response.ContentType = $"multipart/x-mixed-replace; boundary={boundary}";
            response.Headers.CacheControl = "no-store";
            response.Headers["X-Desktop-X"] = display.X.ToString();
            response.Headers["X-Desktop-Y"] = display.Y.ToString();
            response.Headers["X-Desktop-Width"] = display.Width.ToString();
            response.Headers["X-Desktop-Height"] = display.Height.ToString();
            response.Headers["X-Image-Width"] = size.Width.ToString();
            response.Headers["X-Image-Height"] = size.Height.ToString();
            // A recording without explicit fps uses millisecond presentation times.
            var adaptive = seconds.HasValue && fps == null;
            int timebase = adaptive ? 1000 : fps ?? 10;
            response.Headers["X-Frame-Timebase"] = timebase.ToString();
            var pacing = new RecordingPacer();
            var clock = Stopwatch.StartNew();
            var token = session.Token;
            long next = 0, lastSent = 0;
            byte[]? previous = null;
            while (true)
            {
                token.ThrowIfCancellationRequested();
                var due = TimeSpan.FromSeconds((double)next / timebase);
                if (seconds is int length && due > TimeSpan.FromSeconds(length)) due = TimeSpan.FromSeconds(length);
                var wait = due - clock.Elapsed;
                if (wait > TimeSpan.Zero) await Task.Delay(wait, token);
                // Drop missed time slots instead of building up a backlog for slow clients.
                var slot = next == 0 ? 0 : Math.Max(next, (long)(clock.Elapsed.TotalSeconds * timebase));
                if (seconds.HasValue && slot >= seconds.Value * timebase) break;
                if (Desktop.Displays(false).ElementAtOrDefault(monitor.Index) != monitor)
                    throw new IOException("Display layout changed.");
                var frame = capture.Capture(display, "jpg", quality ?? 65, size, video: true);
                if (frame == null) throw new IOException("Desktop capture unavailable.");
                // Keep sampling locally. A quiet screen needs only a heartbeat on the wire.
                if (adaptive && slot - lastSent < 1000 && previous != null && frame.AsSpan().SequenceEqual(previous))
                {
                    next = slot + pacing.IntervalMs;
                    continue;
                }
                var header = $"--{boundary}\r\nContent-Type: image/jpeg\r\nContent-Length: {frame.Length}\r\nX-Frame-Index: {slot}\r\n\r\n";
                long sending = clock.ElapsedMilliseconds;
                var start = Stopwatch.GetTimestamp();
                await response.Body.WriteAsync(Encoding.ASCII.GetBytes(header), token);
                await response.Body.WriteAsync(frame, token);
                await response.Body.WriteAsync("\r\n"u8.ToArray(), token);
                await response.Body.FlushAsync(token);
                metrics.StreamWrite.Record(start, frame.Length);
                if (adaptive)
                {
                    previous = frame;
                    lastSent = slot;
                    pacing.ObserveWrite(clock.ElapsedMilliseconds - sending);
                }
                next = slot + (adaptive ? pacing.IntervalMs : 1);
            }
            await response.Body.WriteAsync(Encoding.ASCII.GetBytes($"--{boundary}--\r\n"), token);
        }
        catch (OperationCanceledException) when (session.IsCancellationRequested) { ctx.Abort(); }
        catch (IOException ex)
        {
            if (!ctx.Response.HasStarted && !session.IsCancellationRequested)
            {
                ctx.Response.Clear();
                return Results.Json(new ApiError(ex.Message), statusCode: 503);
            }
            // Do not send a closing boundary on failure. Recorders must reject partial clips.
            ctx.Abort();
        }
        finally
        {
            lock (_sessions) _sessions.Remove(session);
        }
        return Results.Empty;
    }
}
