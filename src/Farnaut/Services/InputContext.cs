using Farnaut.Models;
using Farnaut.Native;

namespace Farnaut.Services;

// Cheap per-request snapshot. No titles, text, UIA walks or screenshots.
internal sealed record InputContext(nint Hwnd, uint Pid, nint Owner, nint Focus, string Kind, bool Enabled)
{
    public string Handle => $"0x{Hwnd:X8}";

    public static InputContext Read()
    {
        var hwnd = User32.GetForegroundWindow();
        var thread = User32.GetWindowThreadProcessId(hwnd, out var pid);
        var focus = DesktopContext.ReadFocus(thread);
        if (hwnd == 0 || thread == 0 || User32.GetForegroundWindow() != hwnd)
            return new(0, 0, 0, 0, "unknown", false);
        return new(hwnd, pid, User32.GetWindow(hwnd, 4), focus.Handle, focus.Kind, User32.IsWindowEnabled(hwnd));
    }

    public bool SameWindow(InputContext other) => Hwnd != 0 && Hwnd == other.Hwnd && Pid == other.Pid;

    public bool Owns(InputContext other) => other.Owner == Hwnd && Hwnd != 0 && other.Pid == Pid
        && User32.GetWindowThreadProcessId(Hwnd, out var pid) != 0 && pid == Pid;

    public void Check(bool keyboard)
    {
        var now = Read();
        if (!SameWindow(now) || !now.Enabled)
            throw new InvalidOperationException("Foreground window changed or unavailable. Inspect the window before continuing.");
        if (keyboard && (Focus != now.Focus || (Kind == "menu") != (now.Kind == "menu")))
            throw new InvalidOperationException("Keyboard focus changed. Check the destination before continuing.");
    }

    public WindowChange? Change()
    {
        var now = Read();
        var same = SameWindow(now);
        var changed = Focus != now.Focus || Kind != now.Kind;
        if (same && !changed && Enabled == now.Enabled) return null;
        bool? enabled = User32.GetWindowThreadProcessId(Hwnd, out var pid) != 0 && pid == Pid
            ? User32.IsWindowEnabled(Hwnd) : null;
        var relation = same ? "same" : Owns(now) ? "owned" :
            Owner != 0 && now.Hwnd == Owner && Pid == now.Pid ? "returnedToOwner" :
            now.Pid != 0 && now.Pid != Pid ? "otherProcess" : "unknown";
        return new(Handle, now.Handle, relation, enabled, now.Hwnd != 0 && DesktopContext.IsDialog(now.Hwnd),
            now.Kind, changed);
    }
}
