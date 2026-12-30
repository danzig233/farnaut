namespace Farnaut.Models;

// ── 通用响应 ──────────────────────────────────────────────
public sealed record ApiOk(bool Ok = true, string? ActionId = null);

public sealed record ApiError(string Error, bool Ok = false);

/// <summary>附带执行后截图的成功响应</summary>
public sealed record ApiOkWithCapture(
    bool Ok,
    string ActionId,
    AfterCaptureResult? AfterCapture = null, WindowChange? WindowChange = null);

public sealed record WindowChange(string From, string Hwnd, string Relation, bool? TargetEnabled,
    bool Dialog, string Focus, bool FocusChanged);

public sealed record AfterCaptureResult(string Format, string Data, int X, int Y, int Width, int Height,
    int DesktopWidth, int DesktopHeight, string Frame);

// ── Health ────────────────────────────────────────────────
public sealed record HealthResponse(
    bool    Ok,
    string  Version,
    long    UptimeMs,
    long    TotalRequests,
    double  CaptureAvgMs,
    double  InputAvgMs,
    long    ErrorCount,
    string? LastRequestTime,
    string? LastErrorMessage);

// ── Env ──────────────────────────────────────────────────
public sealed record PointerPosition(int X, int Y, string Hwnd);

public sealed record EnvResponse(
    int     ScreenWidth,
    int     ScreenHeight,
    double? DpiScale,
    string? TaskbarPosition,
    string? ActiveWindowTitle,
    string? ActiveProcessName,
    bool    ImeEnabled,
    string? ActiveHwnd,
    int? CursorX, int? CursorY,
    bool IsAdministrator, bool Interactive, bool TerminalEnabled,
    DisplayInfo[] Monitors, PointerPosition? AgentPointer, string MouseMode);

public sealed record DisplayInfo(int Index, int X, int Y, int Width, int Height, bool Primary, double? DpiScale = null)
{
    public System.Drawing.Size Fit(int? maxSide, bool video = false)
    {
        double scale = maxSide.HasValue ? Math.Min(1, (double)maxSide.Value / Math.Max(Width, Height)) : 1;
        int Pixels(int n) => video ? Math.Max(2, (int)Math.Round(n * scale) & ~1)
                                   : Math.Max(1, (int)Math.Round(n * scale));
        return new(Pixels(Width), Pixels(Height));
    }

    // Map the center of each transmitted pixel directly into physical desktop pixels.
    public (int X, int Y) Map(System.Drawing.Size size, int? x, int? y)
    {
        if (x == null || y == null || x < 0 || y < 0 || x >= size.Width || y >= size.Height)
            throw new ArgumentException("Use pixel coordinates inside the returned image.");
        return (X + (int)((2L * x.Value + 1) * Width / (2L * size.Width)),
                Y + (int)((2L * y.Value + 1) * Height / (2L * size.Height)));
    }
}

public sealed record CaptureArea(int? Monitor, int? X, int? Y, int? Width, int? Height)
{
    public (DisplayInfo Monitor, DisplayInfo Bounds)? Resolve(DisplayInfo[] screens, bool region)
    {
        if (!region)
        {
            if (X != null || Y != null || Width != null || Height != null) return null;
            var monitor = screens.ElementAtOrDefault(Monitor ?? 0);
            return monitor == null ? null : (monitor, monitor);
        }
        if (Monitor != null || X is not int x || Y is not int y ||
            Width is not int w || Height is not int h || w < 1 || h < 1) return null;
        var parent = screens.FirstOrDefault(s => x >= s.X && y >= s.Y &&
            (long)x + w <= (long)s.X + s.Width && (long)y + h <= (long)s.Y + s.Height);
        return parent == null ? null : (parent, parent with { X = x, Y = y, Width = w, Height = h });
    }
}
