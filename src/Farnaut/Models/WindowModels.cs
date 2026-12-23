namespace Farnaut.Models;

public sealed record WindowListResponse(WindowInfo[] Windows);

public sealed record WindowInfo(
    string     Hwnd,
    string     Title,
    string     ProcessName,
    WindowRect Rect,
    bool       IsActive,
    uint       Pid,
    bool       Minimized);

public sealed record WindowRect(int X, int Y, int W, int H);

public sealed record FocusRequest(
    string? TitleContains = null,
    string? ProcessName   = null,
    string? Hwnd          = null);
