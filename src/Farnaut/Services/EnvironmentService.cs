using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using Farnaut.Models;
using Farnaut.Native;

namespace Farnaut.Services;

/// <summary>
/// Collects information about the current Windows desktop environment: resolution, DPI, taskbar position, active window, and IME status.
/// </summary>
public sealed class EnvironmentService(Farnaut.Configuration.FarnautConfig config, AgentPointer pointer)
{
    /// <summary>Gets the current environment snapshot.</summary>
    public EnvResponse GetEnv()
    {
        var monitors = Desktop.Displays();
        var primary = monitors.FirstOrDefault();

        // Taskbar Position
        var taskbarPos = GetTaskbarPosition();

        // Active Window
        string? activeTitle = null;
        string? activeProc  = null;
        var fg = User32.GetForegroundWindow();
        if (fg != IntPtr.Zero)
        {
            activeTitle = User32.GetWindowTextString(fg);
            User32.GetWindowThreadProcessId(fg, out var pid);
            try { using var process = Process.GetProcessById((int)pid); activeProc = process.ProcessName; }
            catch { /* Process may have exited */ }
        }

        // IME Status
        var imeEnabled = IsImeActive(fg);

        var cursor = new User32.CURSORINFO { cbSize = Marshal.SizeOf<User32.CURSORINFO>() };
        var hasCursor = User32.GetCursorInfo(ref cursor);
        return new EnvResponse(
            ScreenWidth:       primary?.Width ?? 0,
            ScreenHeight:      primary?.Height ?? 0,
            DpiScale:          primary?.DpiScale,
            TaskbarPosition:   taskbarPos,
            ActiveWindowTitle: activeTitle,
            ActiveProcessName: activeProc,
            ImeEnabled:        imeEnabled,
            ActiveHwnd:        fg == 0 ? null : $"0x{fg:X8}",
            CursorX:           hasCursor ? cursor.ptScreenPos.x : null,
            CursorY:           hasCursor ? cursor.ptScreenPos.y : null,
            IsAdministrator:   Program.Elevated,
            Interactive:       Environment.UserInteractive,
            TerminalEnabled:   config.EnableTerminal && Environment.UserInteractive && OperatingSystem.IsWindowsVersionAtLeast(10, 0, 17763),
            Monitors:          monitors, AgentPointer: pointer.Current, MouseMode: "window");
    }

    // ── Internal Helper Methods ─────────────────────────────────────────

    private static string? GetTaskbarPosition()
    {
        var data = new User32.APPBARDATA { cbSize = (uint)Marshal.SizeOf<User32.APPBARDATA>() };
        User32.SHAppBarMessage(0x00000005 /* ABM_GETTASKBARPOS */, ref data);
        return data.uEdge switch
        {
            0 => "left",
            1 => "top",
            2 => "right",
            3 => "bottom",
            _ => null
        };
    }

    private static bool IsImeActive(IntPtr hwnd)
    {
        if (hwnd == IntPtr.Zero) return false;
        var hImc = User32.ImmGetContext(hwnd);
        if (hImc == IntPtr.Zero) return false;
        var open = User32.ImmGetOpenStatus(hImc);
        User32.ImmReleaseContext(hwnd, hImc);
        return open;
    }
}
