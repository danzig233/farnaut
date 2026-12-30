using System.Runtime.InteropServices;
using Farnaut.Models;
using Farnaut.Native;

namespace Farnaut.Services;

public sealed class InputInjectionService(ScreenCaptureService capture, AutomationService ui, DesktopControl control, AgentMetrics metrics, AgentPointer pointer)
{
    public DesktopControl Control => control;
    public AutomationService Ui => ui;
    // Shared with focus changes. Hold through the optional capture so another request can't interleave.
    public SemaphoreSlim Gate { get; } = new(1);


    private static int Required(int? n, string name) => n ?? throw new ArgumentException($"Missing {name}.");

    public int Validate(InputAction a)
    {
        if (a == null) throw new ArgumentException("Missing action.");
        a = capture.MapFrame(a);
        if (a.WaitClose && (a.Target == null || a.Type != "click"))
            throw new ArgumentException("Use --wait-close with click @REF.");
        if (a.Target != null)
        {
            if (a.Type is not ("click" or "type") || a.Target.Length is < 2 or > 12 ||
                !a.Target.StartsWith('@') || !a.Target.Skip(1).All(char.IsAsciiDigit))
                throw new ArgumentException("Use click or type with an @reference from farnaut observe.");
            if (a.X != null || a.Y != null || a.Modifiers != null || a.Button != null || a.Count != null || a.UseClipboard)
                throw new ArgumentException("Control references cannot be combined with mouse or clipboard options.");
            if (a.Type == "click") return a.WaitClose ? 5000 : 0;
        }
        if (a.Count is < 1 or > 20) throw new ArgumentException("count must be 1..20.");
        if (a.Modifiers != null)
        {
            if (a.Type is not ("click" or "drag" or "scroll") || a.Modifiers.Length > 4 ||
                a.Modifiers.Select(MapVirtualKey).Any(vk => vk is not (>= 0xA0 and <= 0xA3)))
                throw new ArgumentException("Use Ctrl or Shift modifiers on click, drag or scroll.");
        }
        switch (a.Type)
        {
            case "click":
            case "move":
                Desktop.CheckPoint(Required(a.X, "x"), Required(a.Y, "y"));
                AgentPointer.Button(a.Button);
                return (a.Count ?? 1) * 50;
            case "drag":
                AgentPointer.Button(a.Button);
                Desktop.CheckPoint(Required(a.FromX, "fromX"), Required(a.FromY, "fromY"));
                Desktop.CheckPoint(Required(a.ToX, "toX"), Required(a.ToY, "toY"));
                if (a.DurationMs is < 0 or > 5000) throw new ArgumentException("durationMs must be 0..5000.");
                return (a.DurationMs ?? 300) + 50;
            case "scroll":
                if (a.X != null || a.Y != null) Desktop.CheckPoint(Required(a.X, "x"), Required(a.Y, "y"));
                if (Required(a.Amount, "amount") is < -100 or 0 or > 100)
                    throw new ArgumentException("amount must be ±1..100 wheel notches.");
                return 0;
            case "keys":
                if (a.Combo is not { Length: > 0 and <= 10 }) throw new ArgumentException("Provide 1..10 keys in combo.");
                foreach (var key in a.Combo) MapVirtualKey(key);
                return (a.Count ?? 1) * 50;
            case "type":
                if (string.IsNullOrEmpty(a.Text) || a.Text.Length > 16384 || a.Text.Contains('\0'))
                    throw new ArgumentException("Provide 1..16384 characters without NUL.");
                return a.UseClipboard ? 250 : 0;
            case "wait":
                if (a.Ms is < 0 or > 10000) throw new ArgumentException("ms must be 0..10000.");
                return a.Ms ?? 100;
            default: throw new ArgumentException($"Unknown action type: {a.Type}");
        }
    }

    private static void Send(params User32.INPUT[] events)
    {
        var sent = User32.SendInput((uint)events.Length, events, Marshal.SizeOf<User32.INPUT>());
        if (sent != events.Length)
        {
            var error = Marshal.GetLastWin32Error();
            // Release any keys left down if Windows accepted only a prefix of a chord.
            if (sent > 0)
            {
                var releases = events.Skip((int)sent).Where(e => (e.u.ki.dwFlags & User32.KEYEVENTF_KEYUP) != 0).ToArray();
                if (releases.Length != 0) User32.SendInput((uint)releases.Length, releases, Marshal.SizeOf<User32.INPUT>());
            }
            throw new InvalidOperationException($"Windows accepted {sent}/{events.Length} input events (error {error}). Check desktop and elevation.");
        }
    }


    private static void Pause(int ms, CancellationToken token)
    {
        if (ms > 0 && token.WaitHandle.WaitOne(ms)) token.ThrowIfCancellationRequested();
    }


    private static void Keys(string[] combo)
    {
        var codes = combo.Select(MapVirtualKey).ToArray();
        Send(codes.Select(k => User32.CreateKeyInput(k, false))
            .Concat(codes.Reverse().Select(k => User32.CreateKeyInput(k, true))).ToArray());
    }

    public async Task<nint> ExecuteAsync(InputAction a, string? expectedHwnd, Action dispatch, CancellationToken token, Action checkFocus)
    {
        var start = System.Diagnostics.Stopwatch.GetTimestamp();
        try { return await ExecuteCoreAsync(a, expectedHwnd, dispatch, token, checkFocus); }
        finally { if (a.Type != "wait") metrics.Action.Record(start); }
    }

    private async Task<nint> ExecuteCoreAsync(InputAction a, string? expectedHwnd, Action dispatch, CancellationToken token, Action checkFocus)
    {
        token.ThrowIfCancellationRequested();
        Desktop.CheckFocus(expectedHwnd);
        Desktop.CheckFocus(a.ExpectedHwnd);
        a = capture.MapFrame(a);
        if (a.Target != null)
        {
            control.Mark(a.Type + " " + a.Target);
            return await ui.ActAsync(a, dispatch, token, expectedHwnd);
        }
        if (a.Type is "move" or "click" or "drag" or "scroll")
        {
            uint flags = 0;
            foreach (var key in a.Modifiers ?? []) flags |= MapVirtualKey(key) is 0xA0 or 0xA1 ? 4u : 8u;
            await pointer.ExecuteAsync(a, expectedHwnd, flags, dispatch, token);
            return 0;
        }
        if (a.Type == "wait") { await Task.Delay(a.Ms ?? 100, token); return 0; }
        control.Mark(a.Type!);
        if (a.Type == "keys")
        {
            for (int i = 0; i < (a.Count ?? 1); i++)
            {
                if (i > 0) await Task.Delay(50, token);
                Desktop.CheckFocus(expectedHwnd);
                Desktop.CheckFocus(a.ExpectedHwnd);
                token.ThrowIfCancellationRequested();
                checkFocus();
                dispatch();
                Keys(a.Combo!);
            }
        }
        else if (a.UseClipboard) Paste(a.Text!, () => { token.ThrowIfCancellationRequested(); checkFocus(); dispatch(); });
        else
        {
            foreach (var chunk in a.Text!.Chunk(128))
            {
                token.ThrowIfCancellationRequested();
                Desktop.CheckFocus(expectedHwnd);
                Desktop.CheckFocus(a.ExpectedHwnd);
                checkFocus();
                dispatch();
                Send(chunk.SelectMany(c => new[] { User32.CreateUnicodeKeyInput(c, false),
                    User32.CreateUnicodeKeyInput(c, true) }).ToArray());
            }
        }
        return 0;
    }

    private static void Paste(string text, Action beforePaste)
    {
        // WinForms clipboard calls require STA. Avoid replacing copied files or images.
        Exception? failure = null;
        var thread = new Thread(() =>
        {
            try
            {
                var original = Clipboard.GetText();
                if (original.Length == 0 && Clipboard.GetDataObject()?.GetFormats().Length > 0)
                    throw new InvalidOperationException("Clipboard contains non-text data. Use direct Unicode input.");
                Clipboard.SetText(text);
                var sequence = User32.GetClipboardSequenceNumber();
                try { beforePaste(); Keys(["ctrl", "v"]); Thread.Sleep(200); }
                finally
                {
                    if (sequence == User32.GetClipboardSequenceNumber())
                    {
                        if (original.Length > 0) Clipboard.SetText(original);
                        else Clipboard.Clear();
                    }
                }
            }
            catch (Exception ex) { failure = ex; }
        });
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        thread.Join();
        if (failure != null) throw new InvalidOperationException(failure.Message, failure);
    }

    public AfterCaptureResult? CaptureAfter(BatchRequest req, CancellationToken token, Action checkWindow)
    {
        if (req.CaptureAfterMs == null) return null;
        Pause(req.CaptureAfterMs.Value, token);
        checkWindow();
        var (display, bounds) = CaptureBounds(req);
        var shot = capture.Snapshot(display, bounds, req.Format, req.Quality, req.MaxSide)
            ?? throw new InvalidOperationException("Capture failed after input. Verify before retrying.");
        checkWindow();
        return new(req.Format, Convert.ToBase64String(shot.Bytes), bounds.X, bounds.Y, shot.Size.Width,
            shot.Size.Height, bounds.Width, bounds.Height, shot.Frame);
    }

    internal static (DisplayInfo Monitor, DisplayInfo Bounds) CaptureBounds(BatchRequest req) =>
        (req.Region ?? new CaptureArea(req.Monitor, null, null, null, null))
            .Resolve(Desktop.Displays(), req.Region != null)
        ?? throw new ArgumentException("Capture area must fit within one display.");

    private static ushort MapVirtualKey(string name) => name?.Trim().ToUpperInvariant() switch
    {
        "CTRL" or "CONTROL" or "LCTRL"  => 0xA2, // VK_LCONTROL
        "RCTRL" or "RCONTROL"           => 0xA3, // VK_RCONTROL
        "ALT" or "LALT" or "MENU"       => 0xA4, // VK_LMENU
        "RALT"                          => 0xA5, // VK_RMENU
        "SHIFT" or "LSHIFT"             => 0xA0, // VK_LSHIFT
        "RSHIFT"                        => 0xA1, // VK_RSHIFT
        "WIN" or "LWIN"                 => 0x5B, // VK_LWIN
        "RWIN"                          => 0x5C, // VK_RWIN
        "ENTER" or "RETURN"             => 0x0D, // VK_RETURN
        "TAB"                           => 0x09,
        "ESCAPE" or "ESC"               => 0x1B,
        "SPACE"                         => 0x20,
        "BACKSPACE" or "BACK"           => 0x08,
        "DELETE" or "DEL"               => 0x2E,
        "INSERT" or "INS"               => 0x2D,
        "HOME"                          => 0x24,
        "END"                           => 0x23,
        "PAGEUP" or "PGUP"              => 0x21,
        "PAGEDOWN" or "PGDN"            => 0x22,
        "UP"                            => 0x26,
        "DOWN"                          => 0x28,
        "LEFT"                          => 0x25,
        "RIGHT"                         => 0x27,
        "CAPSLOCK"                      => 0x14,
        "NUMLOCK"                       => 0x90,
        "SCROLLLOCK"                    => 0x91,
        "PRINTSCREEN" or "PRTSC"        => 0x2C,
        "F1"  => 0x70, "F2"  => 0x71, "F3"  => 0x72, "F4"  => 0x73,
        "F5"  => 0x74, "F6"  => 0x75, "F7"  => 0x76, "F8"  => 0x77,
        "F9"  => 0x78, "F10" => 0x79, "F11" => 0x7A, "F12" => 0x7B,
        "MINUS" or "-" => 0xBD, "PLUS" or "=" => 0xBB, "COMMA" or "," => 0xBC,
        "PERIOD" or "." => 0xBE, "SLASH" or "/" => 0xBF, "BACKTICK" => 0xC0,
        "BACKSLASH" => 0xDC, "[" => 0xDB, "]" => 0xDD, "SEMICOLON" => 0xBA, "QUOTE" => 0xDE,
        // A-Z, 0-9
        {} s when s.Length == 1 && char.IsAsciiLetterOrDigit(s[0])
            => (ushort)char.ToUpper(s[0]),
        _ => throw new ArgumentException($"Unknown key name: {name}")
    };
}
