using System.Diagnostics;
using System.Text;
using Farnaut.Configuration;
using Farnaut.Models;

namespace Farnaut.Services;

public sealed class ShellService
{
    private readonly FarnautConfig _config;
    private readonly string[] _roots;

    private const int MaxTimeoutMs     = 120_000;
    private const int MaxOutputBytes   = 1 * 1024 * 1024; // 1 MB

    // cmd.exe built-in commands (no standalone .exe; must be invoked via cmd /c)
    private static readonly HashSet<string> CmdBuiltins = new(
        StringComparer.OrdinalIgnoreCase)
    {
        "echo", "dir", "type", "cd", "set", "copy", "del",
        "mkdir", "md", "rmdir", "rd", "ren", "rename",
        "move", "cls", "title", "ver", "vol", "path",
        "pushd", "popd", "mklink", "assoc", "ftype"
    };

    private static readonly HashSet<string> DefaultAllowedCommands = new(
        StringComparer.OrdinalIgnoreCase)
    {
        "cmd", "cmd.exe",
        "powershell", "powershell.exe",
        "pwsh", "pwsh.exe",
        "ping", "ping.exe",
        "ipconfig", "ipconfig.exe",
        "tasklist", "tasklist.exe",
        "systeminfo", "systeminfo.exe",
        "where", "where.exe",
        "dotnet", "dotnet.exe",
        "git", "git.exe",
        "python", "python.exe",
        "node", "node.exe",
        "npm", "npm.cmd",
        // cmd.exe built-ins also added to whitelist; auto-wrapped as cmd /c at runtime
        "echo", "dir", "type", "cd", "set", "copy", "del",
        "mkdir", "md", "rmdir", "rd", "ren", "rename",
        "move", "cls", "title", "ver", "vol", "path",
        "pushd", "popd", "mklink", "assoc", "ftype"
    };

    public ShellService(FarnautConfig config)
    {
        _config = config;
        _roots = config.WorkingDirs
            .Select(d =>
            {
                var full = Path.GetFullPath(d);
                return full.TrimEnd(Path.DirectorySeparatorChar)
                       + Path.DirectorySeparatorChar;
            })
            .ToArray();
    }

    public void CheckCommand(string command)
    {
        var allowed = _config.ShellAllowList is { } list
            ? list.Contains(command, StringComparer.OrdinalIgnoreCase)
            : DefaultAllowedCommands.Contains(command);
        if (!allowed || string.IsNullOrWhiteSpace(command))
            throw new UnauthorizedAccessException($"Command '{command}' is not in the allow-list.");
    }

    public string WorkingDirectory(string? directory)
    {
        if (string.IsNullOrWhiteSpace(directory))
        {
            if (_roots.Length == 0) return Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            return Directory.CreateDirectory(_roots[0]).FullName;
        }
        var full = Path.GetFullPath(directory, _roots.FirstOrDefault() ?? AppContext.BaseDirectory);
        if (!_roots.Any(root => full.StartsWith(root, StringComparison.OrdinalIgnoreCase)
            || Path.TrimEndingDirectorySeparator(full).Equals(Path.TrimEndingDirectorySeparator(root), StringComparison.OrdinalIgnoreCase)))
            throw new UnauthorizedAccessException("Working directory is outside workingDirs.");
        if (!Directory.Exists(full)) throw new DirectoryNotFoundException($"Directory not found: {directory}");
        return full;
    }

    // Keep draining both pipes after the limit, including output with no newline.
    internal sealed class Output
    {
        private readonly StringBuilder _text = new();
        private int _remaining = MaxOutputBytes;
        public bool Truncated { get; private set; }

        public async Task ReadAsync(StreamReader stream, CancellationToken token)
        {
            char[] chunk = new char[4096];
            try
            {
                int n;
                while ((n = await stream.ReadAsync(chunk, token)) > 0)
                    Append(chunk.AsSpan(0, n));
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        }

        public void Append(ReadOnlySpan<char> text)
        {
            lock (_text)
            {
                if (Truncated) return;
                int bytes = Encoding.UTF8.GetByteCount(text);
                if (bytes > _remaining)
                {
                    foreach (var rune in text.EnumerateRunes())
                    {
                        if (rune.Utf8SequenceLength > _remaining) break;
                        _remaining -= rune.Utf8SequenceLength;
                        _text.Append(rune.ToString());
                    }
                    Truncated = true;
                    _text.Append("\n... [TRUNCATED]");
                    return;
                }
                _remaining -= bytes;
                _text.Append(text);
            }
        }

        public override string ToString() => _text.ToString();
    }

    private static async Task WriteInputAsync(StreamWriter writer, string? text, CancellationToken token)
    {
        try
        {
            using (writer)
                if (text != null) await writer.WriteAsync(text.AsMemory(), token);
        }
        catch (IOException) { /* Child closed its input. */ }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
    }

    public async Task<ShellExecResponse> ExecuteAsync(ShellExecRequest req, CancellationToken aborted)
    {
        CheckCommand(req.Command);
        var builtin = CmdBuiltins.Contains(req.Command);
        var start = new ProcessStartInfo
        {
            FileName = builtin ? Path.Combine(Environment.SystemDirectory, "cmd.exe") : req.Command,
            WorkingDirectory = WorkingDirectory(req.WorkingDir),
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            RedirectStandardInput = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = builtin ? Encoding.Unicode : Encoding.UTF8,
            StandardErrorEncoding = builtin ? Encoding.Unicode : Encoding.UTF8
        };
        if (builtin)
        {
            foreach (var arg in new[] { "/d", "/u", "/c", req.Command }) start.ArgumentList.Add(arg);
        }
        foreach (var arg in req.Args ?? []) start.ArgumentList.Add(arg);
        var id = Guid.NewGuid().ToString();
        var sw = Stopwatch.StartNew();
        using var proc = new Process { StartInfo = start };
        try { proc.Start(); }
        catch (System.ComponentModel.Win32Exception ex)
        {
            return new(false, id, -1, "", $"Failed to start process: {ex.Message}", sw.ElapsedMilliseconds, false);
        }

        using var limit = CancellationTokenSource.CreateLinkedTokenSource(aborted);
        limit.CancelAfter(Math.Clamp(req.TimeoutMs, 1000, MaxTimeoutMs));
        var stdout = new Output();
        var stderr = new Output();
        var io = Task.WhenAll(stdout.ReadAsync(proc.StandardOutput, limit.Token),
            (req.MergeStdErr ? stdout : stderr).ReadAsync(proc.StandardError, limit.Token),
            WriteInputAsync(proc.StandardInput, req.Stdin, limit.Token));
        try
        {
            await proc.WaitForExitAsync(limit.Token);
        }
        catch (OperationCanceledException)
        {
            try { proc.Kill(entireProcessTree: true); }
            catch (InvalidOperationException) { /* exited concurrently */ }
        }
        await io;
        aborted.ThrowIfCancellationRequested();
        var timedOut = limit.IsCancellationRequested;
        var code = timedOut ? -1 : proc.ExitCode;
        return new(code == 0, id, code, stdout.ToString(), stderr.ToString(), sw.ElapsedMilliseconds,
            timedOut, stdout.Truncated || stderr.Truncated);
    }
}
