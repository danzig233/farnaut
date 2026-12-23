using Farnaut.Models;
using Farnaut.Native;

namespace Farnaut.Services;

internal sealed record WindowStamp(nint Handle, uint Pid, Rectangle Bounds, string Layout)
{
    public static WindowStamp Read(nint? pinned = null)
    {
        var hwnd = pinned ?? User32.GetForegroundWindow();
        if (pinned != null && (!User32.IsWindowVisible(hwnd) || User32.IsIconic(hwnd)))
            throw new InvalidOperationException("Target window closed, hidden or minimized.");
        User32.GetWindowThreadProcessId(hwnd, out var pid);
        User32.GetWindowRect(hwnd, out var rect);
        return new(hwnd, pid, Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom),
            string.Join("|", Desktop.Displays().Select(d => d.ToString())));
    }
}

internal static class Desktop
{
    public static DisplayInfo[] Displays(bool includeDpi = true) => Screen.AllScreens.OrderByDescending(s => s.Primary)
        .ThenBy(s => s.DeviceName)
        .Select((s, i) => new DisplayInfo(i, s.Bounds.X, s.Bounds.Y, s.Bounds.Width, s.Bounds.Height,
            s.Primary, includeDpi ? Scale(s.Bounds) : null))
        .ToArray();

    // Use our own per-monitor-aware HWND. The foreground app might be DPI virtualized.
    private static double? Scale(Rectangle bounds)
    {
        if (!Environment.UserInteractive || !OperatingSystem.IsWindowsVersionAtLeast(10, 0, 14393)) return null;
        var probe = new NativeWindow();
        try
        {
            probe.CreateHandle(new CreateParams { Style = unchecked((int)0x80000000), // hidden WS_POPUP
                X = bounds.Left + bounds.Width / 2, Y = bounds.Top + bounds.Height / 2, Width = 1, Height = 1 });
            var dpi = User32.GetDpiForWindow(probe.Handle);
            return dpi == 0 ? null : Math.Round(dpi / 96d, 4);
        }
        catch (System.ComponentModel.Win32Exception) { return null; }
        finally { if (probe.Handle != 0) probe.DestroyHandle(); }
    }

    public static DisplayInfo Display(int index) =>
        Displays().ElementAtOrDefault(index) ?? throw new ArgumentException("Invalid monitor. Check farnaut info.");

    public static void CheckPoint(int x, int y)
    {
        if (!Screen.AllScreens.Any(s => s.Bounds.Contains(x, y)))
            throw new ArgumentException($"Point ({x}, {y}) is outside all monitors. Check farnaut info.");
    }

    public static void CheckFocus(string? hwnd)
    {
        if (hwnd != null && !string.Equals(hwnd, $"0x{User32.GetForegroundWindow():X8}", StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Foreground window changed. Check farnaut windows before retrying.");
    }
}
