using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using Farnaut.Models;
using Farnaut.Native;
namespace Farnaut.Services;
/// <summary>
/// Window management service: List visible windows and bring target windows to front.
/// </summary>
public sealed class WindowManagementService
{
    // ── Window List ────────────────────────────────────────
    public WindowListResponse ListWindows()
    {
        var fg = User32.GetForegroundWindow();
        var result = new List<WindowInfo>();
        User32.EnumWindows((hwnd, _) =>
        {
            // Collect only visible windows
            if (!User32.IsWindowVisible(hwnd)) return true;
            // Filter windows without titles
            var title = User32.GetWindowTextString(hwnd);
            if (string.IsNullOrWhiteSpace(title)) return true;
            // Filter minimized/invisible windows
            User32.GetWindowRect(hwnd, out var rect);
            int w = rect.Right - rect.Left;
            int h = rect.Bottom - rect.Top;
            if (w <= 0 || h <= 0) return true;
            // Get process name
            string procName = "unknown";
            User32.GetWindowThreadProcessId(hwnd, out var pid);
            try { using var process = Process.GetProcessById((int)pid); procName = process.ProcessName; }
            catch { /* Process may have exited */ }
            result.Add(new WindowInfo(
                Hwnd:        $"0x{hwnd:X8}",
                Title:       title,
                ProcessName: procName,
                Rect:        new WindowRect(rect.Left, rect.Top, w, h),
                IsActive:    hwnd == fg,
                Pid:         pid,
                Minimized:   User32.IsIconic(hwnd)));
            return true; // Continue enumeration
        }, IntPtr.Zero);
        return new WindowListResponse(result.ToArray());
    }
    public WindowInfo? FocusWindow(FocusRequest req)
    {
        var window = ListWindows().Windows.FirstOrDefault(w =>
            (req.Hwnd == null || w.Hwnd.Equals(req.Hwnd, StringComparison.OrdinalIgnoreCase)) &&
            (req.TitleContains == null || w.Title.Contains(req.TitleContains, StringComparison.OrdinalIgnoreCase)) &&
            (req.ProcessName == null || w.ProcessName.Equals(req.ProcessName, StringComparison.OrdinalIgnoreCase)));
        if (window == null) return null;
        var target = (IntPtr)Convert.ToInt64(window.Hwnd, 16);
        if (User32.IsIconic(target)) User32.ShowWindowAsync(target, User32.SW_RESTORE);
        User32.SetForegroundWindow(target);
        for (int i = 0; i < 20; i++)
        {
            if (User32.GetForegroundWindow() == target && !User32.IsIconic(target))
                return window with { IsActive = true, Minimized = false };
            Thread.Sleep(20);
        }
        throw new InvalidOperationException("Windows did not switch focus. Check farnaut windows before sending input.");
    }
}
