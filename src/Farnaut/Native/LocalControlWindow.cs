using System.Runtime.InteropServices;
using Farnaut.Services;

namespace Farnaut.Native;

// The only path to pause is the explicit shortcut. Device notifications only
// refresh a hint. Never request RID_INPUT, raw key data, buttons or motion.
internal sealed class LocalControlWindow : NativeWindow, IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    private struct Device(ushort usage, uint flags, nint target)
    {
        public ushort Page = 1, Usage = usage;
        public uint Flags = flags;
        public nint Target = target;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct InputHeader
    {
        public uint Type, Size;
        public nint Device, Param;
    }
    [DllImport("user32.dll")]
    private static extern bool RegisterRawInputDevices(Device[] devices, uint count, uint size);
    [DllImport("user32.dll")]
    private static extern uint GetRawInputData(nint packet, uint command, out InputHeader header, ref uint size, uint headerSize);
    [DllImport("user32.dll")]
    private static extern bool RegisterHotKey(nint hwnd, int id, uint modifiers, uint key);
    [DllImport("user32.dll")]
    private static extern bool UnregisterHotKey(nint hwnd, int id);

    private readonly DesktopControl _control;
    public bool Hotkey { get; }
    public bool Hints { get; private set; }

    public void SetHints(bool enabled)
    {
        uint flags = enabled ? 0x100u : 1u; // INPUTSINK or REMOVE
        nint target = enabled ? Handle : 0;
        bool registered = RegisterRawInputDevices([new(2, flags, target), new(6, flags, target)], 2,
            (uint)Marshal.SizeOf<Device>());
        Hints = enabled && registered;
        if (!Hints) _control.Activity.Clear();
    }

    public LocalControlWindow(DesktopControl control)
    {
        _control = control;
        CreateHandle(new CreateParams { Parent = -3, Caption = "Farnaut desktop control" });
        Hotkey = RegisterHotKey(Handle, 1, 0x4003, 0x13); // Ctrl+Alt+Pause
        SetHints(true);
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == 0x0312 && m.WParam == 1) _control.Pause();
        if (m.Msg == 0x00FF && Hints)
        {
            uint size = (uint)Marshal.SizeOf<InputHeader>();
            const uint headerOnly = 0x10000005;
            if (GetRawInputData(m.LParam, headerOnly, out var header, ref size, size) == size && header.Device != 0)
                _control.Activity.Touch(header.Type, Environment.TickCount64);
        }
        base.WndProc(ref m);
    }

    public void Dispose()
    {
        if (Hotkey) UnregisterHotKey(Handle, 1);
        if (Hints) SetHints(false);
        DestroyHandle();
    }
}
