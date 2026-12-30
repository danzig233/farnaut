namespace Farnaut.Models;

// Single actions and batch items share the same validation and execution path.
// Coordinates are nullable so that an omitted value never becomes a click at (0,0).
public sealed record InputAction(
    string? Type = null,
    int? X = null, int? Y = null,
    string? Button = null, int? Count = null,
    int? FromX = null, int? FromY = null, int? ToX = null, int? ToY = null,
    int? Amount = null, int? DurationMs = null,
    string[]? Combo = null, string? Text = null, bool UseClipboard = false,
    int? Ms = null, string[]? Modifiers = null,
    int? CaptureAfterMs = null, string? ExpectedHwnd = null, int Monitor = 0,
    string? Target = null, bool WaitClose = false,
    string? Frame = null, int? Quality = null, int? MaxSide = null);

public sealed record BatchRequest(InputAction[] Actions, int? CaptureAfterMs = null,
    string? ExpectedHwnd = null, int Monitor = 0, int? Quality = null, int? MaxSide = null, string? Verify = null,
    int? TimeoutMs = null, bool Dialog = false, CaptureArea? Region = null, string Format = "jpg");

public sealed record InputVerification(string State, long ElapsedMs, object? Match = null);

public sealed record BatchResponse(
    bool Ok, string ActionId, int ExecutedCount, int? FailedAtIndex = null,
    string? Error = null, AfterCaptureResult? AfterCapture = null, string? Outcome = null, bool? Verified = null,
    InputVerification? Verification = null, WindowChange? WindowChange = null);
