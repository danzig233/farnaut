using System.ComponentModel;
using System.Diagnostics;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace Farnaut.Native;

// One local Windows pseudoconsole per connection. ConPTY needs synchronous pipe handles.
internal sealed class PseudoConsole : IDisposable
{
    private const int ExtendedStartupInfoPresent = 0x00080000;
    private const int ProcThreadAttributePseudoConsole = 0x00020016;
    private nint _console;
    public AnonymousPipeServerStream Input { get; } = new(PipeDirection.Out);
    public AnonymousPipeServerStream Output { get; } = new(PipeDirection.In);
    public Process Process { get; private set; } = null!;

    public PseudoConsole(string shell, string directory, int cols, int rows)
    {
        try
        {
            Marshal.ThrowExceptionForHR(CreatePseudoConsole(Size(cols, rows),
                Input.ClientSafePipeHandle, Output.ClientSafePipeHandle, 0, out _console));
            Process = Start(shell, directory);
            Input.DisposeLocalCopyOfClientHandle();
            Output.DisposeLocalCopyOfClientHandle();
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    private static Coord Size(int cols, int rows)
    {
        if (cols is < 1 or > 1000 || rows is < 1 or > 500)
            throw new ArgumentException("Terminal size must be 1..1000 columns by 1..500 rows.");
        return new Coord((short)cols, (short)rows);
    }

    public void Resize(int cols, int rows)
    {
        lock (Input)
            if (_console != 0)
                Marshal.ThrowExceptionForHR(ResizePseudoConsole(_console, Size(cols, rows)));
    }

    private Process Start(string shell, string directory)
    {
        // Do not resolve the shell through the remotely selected working directory.
        var (exe, options) = shell switch
        {
            "cmd" => (Path.Combine(Environment.SystemDirectory, "cmd.exe"), "/d"),
            "powershell" => (Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"), "-NoLogo"),
            "pwsh" => (Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"PowerShell\7\pwsh.exe"), "-NoLogo"),
            _ => throw new ArgumentException("Unsupported shell.")
        };
        nint size = 0;
        InitializeProcThreadAttributeList(0, 1, 0, ref size);
        var list = Marshal.AllocHGlobal(size);
        var initialized = false;
        try
        {
            initialized = InitializeProcThreadAttributeList(list, 1, 0, ref size);
            if (!initialized || !UpdateProcThreadAttribute(list, 0, ProcThreadAttributePseudoConsole,
                _console, IntPtr.Size, 0, 0))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            var info = new StartupInfoEx { cb = Marshal.SizeOf<StartupInfoEx>(), attributes = list };
            if (!CreateProcess(exe, new StringBuilder($"\"{exe}\" {options}"), 0, 0, false,
                ExtendedStartupInfoPresent, 0, directory, ref info, out var pi))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            using var thread = new SafeWaitHandle(pi.thread, true);
            using var process = new SafeProcessHandle(pi.process, true);
            var child = Process.GetProcessById(pi.pid);
            _ = child.Handle; // Keep the process handle valid until exit status has been read.
            return child;
        }
        finally
        {
            if (initialized) DeleteProcThreadAttributeList(list);
            Marshal.FreeHGlobal(list);
        }
    }

    // Close may block on older Windows releases. Keep draining Output on a separate task.
    public void Close()
    {
        nint handle;
        lock (Input) handle = Interlocked.Exchange(ref _console, 0);
        if (handle != 0) ClosePseudoConsole(handle);
    }

    public void Dispose()
    {
        Output.Dispose();
        Close();
        Input.Dispose();
        Process?.Dispose();
    }

    [StructLayout(LayoutKind.Sequential)]
    private readonly record struct Coord(short X, short Y);

    [StructLayout(LayoutKind.Sequential)]
    private struct StartupInfoEx
    {
        public int cb;
        public nint reserved, desktop, title;
        public int x, y, width, height, columns, rows, fill, flags;
        public short show, reservedSize;
        public nint reservedBytes, stdin, stdout, stderr, attributes;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInformation
    {
        public nint process, thread;
        public int pid, tid;
    }

    [DllImport("kernel32.dll")]
    private static extern int CreatePseudoConsole(Coord size, SafePipeHandle input, SafePipeHandle output, int flags, out nint console);
    [DllImport("kernel32.dll")]
    private static extern int ResizePseudoConsole(nint console, Coord size);
    [DllImport("kernel32.dll")]
    private static extern void ClosePseudoConsole(nint console);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool InitializeProcThreadAttributeList(nint list, int count, int flags, ref nint size);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool UpdateProcThreadAttribute(nint list, int flags, nint attribute, nint value, nint size, nint previous, nint returned);
    [DllImport("kernel32.dll")]
    private static extern void DeleteProcThreadAttributeList(nint list);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CreateProcess(string application, StringBuilder commandLine, nint processAttrs, nint threadAttrs,
        bool inherit, int flags, nint environment, string directory, ref StartupInfoEx info, out ProcessInformation process);
}
