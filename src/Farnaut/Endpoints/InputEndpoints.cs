using Farnaut.Models;
using Farnaut.Native;
using Farnaut.Services;

namespace Farnaut.Endpoints;

public static class InputEndpoints
{
    public static void MapInputEndpoints(this WebApplication app)
    {
        foreach (var type in new[] { "click", "move", "drag", "scroll", "keys", "type" })
        {
            app.MapPost($"/v1/input/{type}", (InputAction req, InputInjectionService input, CancellationToken token) =>
                Run(new BatchRequest([req with { Type = type }], req.CaptureAfterMs, null, req.Monitor, req.Quality, req.MaxSide), input, true, token));
        }
        app.MapPost("/v1/input/batch", (BatchRequest req, InputInjectionService input, CancellationToken token) =>
            Run(req, input, false, token));
        // Older hosts must never treat image pixels as desktop coordinates or type a
        // field replacement into the current focus because they ignored a new property.
        app.MapPost("/v1/input/pointer", (BatchRequest req, InputInjectionService input, CancellationToken token) =>
            Run(req, input, false, token));
        app.MapPost("/v1/input/agent", (BatchRequest req, InputInjectionService input, CancellationToken token) =>
            Run(req, input, false, token));
    }

    private static async Task<IResult> Run(BatchRequest req, InputInjectionService input, bool single, CancellationToken token)
    {
        var id = Guid.NewGuid().ToString();
        int index = 0;
        bool started = false, leased = false, entered = false;
        IResult Fail(string error, int status, string outcome = "notExecuted", int? at = null) =>
            Results.Json(new BatchResponse(false, id, index, at, error, Outcome: outcome,
                Verified: req.Verify == null ? null : false), statusCode: status);

        if (req.Actions is not { Length: >= 1 and <= 64 } || req.CaptureAfterMs is < 0 or > 5000)
            return Fail("Provide 1..64 actions and captureAfterMs between 0 and 5000.", 400);
        if (req.Quality is < 1 or > 100 || req.MaxSide is < 64 or > 16384 ||
            (req.CaptureAfterMs == null && (req.Quality != null || req.MaxSide != null)))
            return Fail("Use quality 1..100 and maxSide 64..16384 with a capture.", 400);
        if (req.Verify != null && (string.IsNullOrWhiteSpace(req.Verify) || req.Verify.Length > 128))
            return Fail("Verify requires a control name of 1..128 characters.", 400);
        if (!Environment.UserInteractive) return Fail("Desktop input requires an interactive Windows session.", 409);
        int validating = 0;
        try
        {
            if (req.CaptureAfterMs != null) Desktop.Display(req.Monitor);
            int delay = req.CaptureAfterMs ?? 0;
            for (; validating < req.Actions.Length; validating++)
            {
                if ((req.Verify != null || req.CaptureAfterMs != null) &&
                    input.Ui.BoundHandle(req.Actions[validating]?.Target) != null)
                    return Fail("Use observe --hwnd again to check a window-bound action. Omit --out and --verify.", 400, at: validating);
                delay += input.Validate(req.Actions[validating]);
                if (delay > 20000) throw new ArgumentException("Keep total action delays within 20 seconds.");
            }
        }
        catch (Exception ex) when (ex is InvalidOperationException or ArgumentException)
        {
            return Fail(ex.Message, ex is ArgumentException ? 400 : 409, at: validating);
        }

        try
        {
            var lease = input.Control.Begin();
            leased = true;
            using var combined = CancellationTokenSource.CreateLinkedTokenSource(token, lease);
            var cancel = combined.Token;
            await input.Gate.WaitAsync(cancel);
            entered = true;
            foreach (var action in req.Actions)
            {
                started = false;
                var owner = await input.ExecuteAsync(action, req.ExpectedHwnd, () => started = true, cancel);
                index++;
                started = false;
                if (!action.WaitClose) continue;
                for (int poll = 0; poll < 50 && User32.IsWindow(owner); poll++)
                    await Task.Delay(100, cancel);
                if (User32.IsWindow(owner))
                    return Fail("Click sent. Window did not close. Check before retrying.", 408, "executed", index - 1);
            }
            if (req.Verify != null)
            {
                var waiting = System.Diagnostics.Stopwatch.StartNew();
                while (true)
                {
                    try
                    {
                        if (await input.Ui.WaitAsync(req.Verify, Math.Max(1, 5000 - (int)waiting.ElapsedMilliseconds), cancel) != null)
                            break;
                    }
                    catch (InvalidOperationException) when (waiting.ElapsedMilliseconds < 5000)
                    {
                        // A successful action can replace the foreground between two reads.
                        await Task.Delay(100, cancel);
                        continue;
                    }
                    return Fail("Input sent. Expected control did not appear. Check before retrying.", 408, "executed");
                }
            }
            var after = input.CaptureAfter(req.CaptureAfterMs, req.Monitor, req.Quality, req.MaxSide, cancel);
            return single ? Results.Ok(new ApiOkWithCapture(true, id, after))
                : Results.Ok(new BatchResponse(true, id, index, AfterCapture: after,
                    Verified: req.Verify == null ? null : true));
        }
        catch (Exception ex) when (ex is InvalidOperationException or TimeoutException or ArgumentException ||
            (ex is OperationCanceledException && !token.IsCancellationRequested) || AutomationService.ProviderError(ex))
        {
            var outcome = started ? "unknown" : index == 0 ? "notExecuted" : "executed";
            var error = ex switch
            {
                OperationCanceledException => "Desktop input explicitly paused. Resume locally in the tray.",
                TimeoutException => "UI Automation timed out. Inspect state before retrying.",
                _ when AutomationService.ProviderError(ex) => "UI Automation unavailable. Inspect state before retrying.",
                _ => ex.Message
            };
            return Fail(error, ex is TimeoutException ? 504 : single ? 409 : 200, outcome,
                index < req.Actions.Length ? index : null);
        }
        finally
        {
            if (entered) input.Gate.Release();
            if (leased) input.Control.End();
        }
    }
}
