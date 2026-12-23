using System.Runtime.InteropServices;
using Farnaut.Models;
using Farnaut.Native;

namespace Farnaut.Services;

// A logical pointer owned by this host. Only post window-local client messages.
// No system cursor relocation, global mouse button presses or physical modifiers.
public sealed class AgentPointer(DesktopControl control)
{
    private PointerPosition? _last;
    public PointerPosition? Current => Volatile.Read(ref _last);

    [DllImport("user32.dll")] private static extern nint WindowFromPoint(User32.POINT point);
    [DllImport("user32.dll")] private static extern nint GetAncestor(nint hwnd, uint flags);
    [DllImport("user32.dll")] private static extern bool ScreenToClient(nint hwnd, ref User32.POINT point);
    [DllImport("user32.dll")] private static extern bool GetClientRect(nint hwnd, out User32.RECT rect);
    [DllImport("user32.dll")] private static extern bool IsWindowEnabled(nint hwnd);
    [DllImport("user32.dll")] private static extern bool PhysicalToLogicalPointForPerMonitorDPI(nint hwnd, ref User32.POINT point);
    [DllImport("user32.dll")] private static extern nint GetWindowDpiAwarenessContext(nint hwnd);
    [DllImport("user32.dll")] private static extern nint SetThreadDpiAwarenessContext(nint context);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool PostMessageW(nint hwnd, uint msg, nuint flags, nint point);

    public static (uint Down, uint Mask) Button(string? name) => name?.ToLowerInvariant() switch
    {
        null or "left" => (0x201, 1),
        "right" => (0x204, 2),
        "middle" => (0x207, 16),
        _ => throw new ArgumentException("Choose left, middle or right.")
    };

    private static User32.POINT Native(Point p) => new() { x = p.X, y = p.Y };
    private static InvalidOperationException Unsupported() =>
        new("No supported window client at this point. Observe the target and use a control reference.");

    private static nint Coordinates(nint window, nint root, Point point, bool wheel = false, bool drag = false)
    {
        // Convert physical desktop pixels into the receiving window's DPI context.
        // Restore our per-monitor context before the thread can be reused.
        var p = Native(point);
        if (!PhysicalToLogicalPointForPerMonitorDPI(drag ? root : window, ref p)) throw Unsupported();
        var old = SetThreadDpiAwarenessContext(GetWindowDpiAwarenessContext(window));
        if (old == 0) throw Unsupported();
        try
        {
            var client = p;
            if (!ScreenToClient(window, ref client) || !GetClientRect(window, out var bounds)) throw Unsupported();
            if (!drag && (client.x < 0 || client.y < 0 || client.x >= bounds.Right || client.y >= bounds.Bottom))
                throw Unsupported();
            if (!wheel) p = client;
            if (p.x is < short.MinValue or > short.MaxValue || p.y is < short.MinValue or > short.MaxValue)
                throw Unsupported();
            return (p.y << 16) | (p.x & 65535);
        }
        finally { SetThreadDpiAwarenessContext(old); }
    }

    private static void Post(nint target, uint message, uint flags, nint data)
    {
        // Coordinates already use the recipient’s DPI. Posting from our per-monitor
        // context would scale mouse messages a second time for DPI-unaware windows.
        var old = SetThreadDpiAwarenessContext(GetWindowDpiAwarenessContext(target));
        if (old == 0) throw Unsupported();
        try
        {
            if (!PostMessageW(target, message, flags, data))
                throw new InvalidOperationException($"Window rejected pointer input ({Marshal.GetLastWin32Error()}). Verify state.");
        }
        finally { SetThreadDpiAwarenessContext(old); }
    }

    private Point ScrollPoint()
    {
        var hwnd = User32.GetForegroundWindow();
        if (Current is { } previous && previous.Hwnd == $"0x{hwnd:X8}") return new(previous.X, previous.Y);
        if (!User32.GetWindowRect(hwnd, out var rect)) throw Unsupported();
        return new((rect.Left + rect.Right) / 2, (rect.Top + rect.Bottom) / 2);
    }

    internal async Task ExecuteAsync(InputAction a, string? guard, uint modifiers, Action dispatch, CancellationToken token)
    {
        var start = a.Type == "drag" ? new Point(a.FromX!.Value, a.FromY!.Value) :
            a.X is int x ? new Point(x, a.Y!.Value) : ScrollPoint();
        var target = WindowFromPoint(Native(start));
        var root = GetAncestor(target, 2); // GA_ROOT
        if (target == 0 || root == 0 || !IsWindowEnabled(target) || !IsWindowEnabled(root)) throw Unsupported();
        var owner = $"0x{root:X8}";
        User32.GetWindowThreadProcessId(target, out uint pid);
        if (pid == Environment.ProcessId) throw Unsupported();
        void Check()
        {
            token.ThrowIfCancellationRequested();
            Desktop.CheckFocus(guard);
            Desktop.CheckFocus(a.ExpectedHwnd);
            User32.GetWindowThreadProcessId(target, out var current);
            if (current != pid || !User32.IsWindow(target) ||
                ((guard != null || a.ExpectedHwnd != null) && User32.GetForegroundWindow() != root))
                throw new InvalidOperationException("Pointer target changed or is covered. Observe again.");
        }
        void Mark(Point pt)
        {
            Volatile.Write(ref _last, new PointerPosition(pt.X, pt.Y, owner));
            control.Mark(a.Type!, pt.X, pt.Y);
        }

        var local = Coordinates(target, root, start);
        var wheel = a.Type == "scroll" ? Coordinates(target, root, start, wheel: true) : 0;
        if (a.Type == "drag")
        {
            var end = new Point(a.ToX!.Value, a.ToY!.Value);
            if (GetAncestor(WindowFromPoint(Native(end)), 2) != root)
                throw new InvalidOperationException("Independent dragging must stay within one window.");
            Coordinates(target, root, end, drag: true);
        }
        Check();
        dispatch();
        Post(target, 0x200, modifiers, local); // WM_MOUSEMOVE
        Mark(start);
        if (a.Type == "move") return;
        if (a.Type == "scroll")
        {
            Post(target, 0x20a, modifiers | ((uint)(a.Amount!.Value * 120) << 16), wheel);
            return;
        }
        var (down, mask) = Button(a.Button);
        for (int n = 0; n < (a.Count ?? 1); n++)
        {
            if (n != 0) await Task.Delay(50, token);
            Check();
            if (WindowFromPoint(Native(start)) != target) throw Unsupported();
            Post(target, n % 2 == 0 ? down : down + 2, modifiers | mask, local);
            try
            {
                if (a.Type != "drag") continue;
                int duration = a.DurationMs ?? 300, steps = Math.Max(1, duration / 16);
                for (int i = 1; i <= steps; i++)
                {
                    await Task.Delay(duration / steps, token);
                    Check();
                    var pt = new Point(start.X + (a.ToX!.Value - start.X) * i / steps,
                        start.Y + (a.ToY!.Value - start.Y) * i / steps);
                    local = Coordinates(target, root, pt, drag: true);
                    Post(target, 0x200, modifiers | mask, local);
                    Mark(pt);
                }
            }
            finally
            {
                User32.GetWindowThreadProcessId(target, out var current);
                if (current == pid) Post(target, down + 1, modifiers, local);
            }
        }
    }
}
