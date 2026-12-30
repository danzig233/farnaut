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
        // Fail before dispatch on hosts that would ignore a region, dialog or transition check.
        app.MapPost("/v1/input/checked", (BatchRequest req, InputInjectionService input, CancellationToken token) =>
            Run(req, input, false, token, checkedRequest: true));
        app.MapPost("/v1/input/agent", (BatchRequest req, InputInjectionService input, CancellationToken token) =>
            Run(req, input, false, token));
    }

    private static async Task<IResult> Run(BatchRequest req, InputInjectionService input, bool single, CancellationToken token, bool checkedRequest = false)
    {
        var id = Guid.NewGuid().ToString();
        int index = 0;
        bool started = false, leased = false, entered = false;
        bool checking = req.Verify != null || req.Dialog;
        InputContext? source = null;
        InputVerification? verification = null;
        bool? Verified() => !checking ? null : verification?.State is "enabled" or "appeared" or "dialog";
        IResult Fail(string error, int status, string outcome = "notExecuted", int? at = null) =>
            Results.Json(new BatchResponse(false, id, index, at, error, Outcome: outcome,
                Verified: Verified(), Verification: verification, WindowChange: source?.Change()), statusCode: status);

        if (req.Actions is not { Length: >= 1 and <= 64 } || req.CaptureAfterMs is < 0 or > 5000)
            return Fail("Provide 1..64 actions and captureAfterMs between 0 and 5000.", 400);
        if (req.Quality is < 1 or > 100 || req.MaxSide is < 64 or > 16384 ||
            (req.CaptureAfterMs == null && (req.Quality != null || req.MaxSide != null)))
            return Fail("Use quality 1..100 and maxSide 64..16384 with a capture.", 400);
        if (req.Verify != null && (string.IsNullOrWhiteSpace(req.Verify) || req.Verify.Length > 128))
            return Fail("Verify requires a control name of 1..128 characters.", 400);
        if (req.TimeoutMs is < 100 or > 15000 || req.TimeoutMs != null && !checking ||
            req.Dialog && (req.Verify != null || req.CaptureAfterMs != null))
            return Fail("Use timeoutMs 100..15000 with verify or dialog. Dialog cannot be combined with verify or capture.", 400);
        if (req.Format is not ("jpg" or "png") || req.Region != null && req.CaptureAfterMs == null ||
            req.Format == "png" && (req.Quality != null || req.MaxSide != null || req.Region == null))
            return Fail("Use a valid region with captureAfterMs. PNG requires a native region without compression options.", 400);
        if (!Environment.UserInteractive) return Fail("Desktop input requires an interactive Windows session.", 409);
        int validating = 0;
        nint? pinned = null;
        try
        {
            if (req.CaptureAfterMs != null) InputInjectionService.CaptureBounds(req);
            int delay = req.CaptureAfterMs ?? 0;
            for (; validating < req.Actions.Length; validating++)
            {
                var bound = input.Ui.BoundHandle(req.Actions[validating]?.Target);
                if (bound != null)
                {
                    if (req.CaptureAfterMs != null || req.Dialog || (req.Verify != null && !checkedRequest))
                        return Fail("Window-bound actions support only a bound verification on input/checked.", 400, at: validating);
                    if (checking && pinned != null && pinned != bound)
                        return Fail("Use one target window for verification.", 400, at: validating);
                    pinned = bound;
                }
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
            if (pinned != null && checking && (req.ExpectedHwnd != null || req.Actions.Any(a =>
                a.Type != "wait" && (a.ExpectedHwnd != null || input.Ui.BoundHandle(a.Target) != pinned))))
                return Fail("Verify only references bound to the same window.", 400);
            source = InputContext.Read();
            var lease = input.Control.Begin();
            leased = true;
            using var combined = CancellationTokenSource.CreateLinkedTokenSource(token, lease);
            var cancel = combined.Token;
            await input.Gate.WaitAsync(cancel);
            entered = true;
            Desktop.CheckFocus(req.ExpectedHwnd);
            var baseline = req.Verify == null ? null :
                await input.Ui.BeforeAsync(req.Verify, pinned ?? source.Hwnd, cancel);
            foreach (var action in req.Actions)
            {
                started = false;
                var bound = input.Ui.BoundHandle(action.Target);
                // A single unguarded pointer message may target another visible client area.
                var foreground = bound == null && action.Type != "wait" &&
                    (action.Target != null || action.Type is "keys" or "type" || req.ExpectedHwnd != null ||
                     checking || req.Region != null || req.Actions.Length > 1);
                if (foreground) source.Check(false);
                var guard = req.ExpectedHwnd ?? (foreground ? source.Handle : null);
                var owner = await input.ExecuteAsync(action, guard, () => started = true, cancel, () => source.Check(true));
                index++;
                started = false;
                if (!action.WaitClose) continue;
                for (int poll = 0; poll < 50 && User32.IsWindow(owner); poll++)
                    await Task.Delay(100, cancel);
                if (User32.IsWindow(owner))
                    return Fail("Click sent. Window did not close. Check before retrying.", 408, "executed", index - 1);
            }
            int timeout = req.TimeoutMs ?? 5000;
            if (baseline != null)
                verification = await input.Ui.VerifyAsync(req.Verify!, baseline, pinned != null, timeout, cancel);
            else if (req.Dialog)
                verification = await input.Ui.WaitDialogAsync(source, timeout, cancel);

            var after = input.CaptureAfter(req, cancel, () =>
            {
                if (req.Region != null || checking) source.Check(false);
            });
            if (single) return Results.Ok(new ApiOkWithCapture(true, id, after, source.Change()));
            bool ok = Verified() != false;
            return Results.Ok(new BatchResponse(ok, id, index,
                Error: ok ? null : "Input sent. Effect unconfirmed. Inspect the target before retrying.",
                AfterCapture: after, Verified: Verified(), Verification: verification,
                Outcome: checking ? "executed" : null, WindowChange: source.Change()));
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
