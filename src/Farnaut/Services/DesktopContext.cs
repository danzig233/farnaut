using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using Farnaut.Native;

namespace Farnaut.Services;

// This hot path must never walk UI Automation, capture pixels, or read arbitrary UI text.
internal static class DesktopContext
{
    private static string ClassName(nint hwnd)
    {
        var name = new StringBuilder(96);
        return hwnd != 0 && User32.GetClassName(hwnd, name, name.Capacity) > 0
            ? name.ToString().ToLowerInvariant() : "";
    }

    internal static bool IsDialog(nint hwnd) => ClassName(hwnd) == "#32770" || User32.GetWindow(hwnd, 4) != 0;

    internal static (nint Handle, string Kind) ReadFocus(uint thread)
    {
        var info = new User32.GUITHREADINFO { cbSize = Marshal.SizeOf<User32.GUITHREADINFO>() };
        if (thread == 0 || !User32.GetGUIThreadInfo(thread, ref info)) return (0, "unknown");
        return (info.focus, ClassName(info.focus) switch
        {
            _ when (info.flags & 0x1c) != 0 => "menu",
            _ when info.focus == 0 => "none",
            var c when c.Contains("edit") || info.caret != 0 => "edit",
            var c when c.Contains("button") => "button",
            var c when c.Contains("list") => "list",
            var c when c.Contains("combobox") => "combo",
            _ => "other"
        });
    }

    public static string Read(DesktopControl control)
    {
        var hwnd = User32.GetForegroundWindow();
        if (!Environment.UserInteractive || hwnd == 0) return "desktop=unavailable";
        var thread = User32.GetWindowThreadProcessId(hwnd, out var pid);
        var app = $"pid-{pid}";
        try
        {
            using var process = Process.GetProcessById((int)pid);
            var name = process.ProcessName;
            if (name.Length > 0 && name.All(c => char.IsAsciiLetterOrDigit(c) || c is '.' or '-' or '_'))
                app = name[..Math.Min(20, name.Length)];
        }
        catch (Exception ex) when (ex is ArgumentException or InvalidOperationException or Win32Exception) { }

        var focus = ReadFocus(thread).Kind;
        var dialog = IsDialog(hwnd) ? " dialog" : "";
        if (User32.GetForegroundWindow() != hwnd) return "desktop=changing";
        var suffix = $" hwnd=0x{hwnd:X8} focus={focus}{dialog}{(Program.Elevated ? " admin" : "")}" +
            (control.Paused ? " paused" : "") + control.Activity.Hint(Environment.TickCount64);
        return "app=" + app[..Math.Min(app.Length, 80 - suffix.Length)] + suffix;
    }

    public static async Task Attach(HttpContext ctx, RequestDelegate next)
    {
        var path = ctx.Request.Path;
        var header = ctx.Request.Headers.ContainsKey("X-Farnaut-Context") ? "X-Farnaut-Context" : "X-Clawdos-Context";
        if (ctx.Request.Headers[header] == "1" &&
            (path.StartsWithSegments("/v1/input") || path == "/v1/window/focus" ||
             path == "/v1/screen/capture" || path == "/v1/screen/region/capture" || path == "/v1/agent/observe" || path == "/v1/agent/wait"))
        {
            ctx.Response.OnStarting(() =>
            {
                ctx.Response.Headers[header] = Read(ctx.RequestServices.GetRequiredService<DesktopControl>());
                return Task.CompletedTask;
            });
        }
        await next(ctx);
    }
}
