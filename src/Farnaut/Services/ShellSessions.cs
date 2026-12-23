using Timer = System.Threading.Timer;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using Farnaut.Configuration;
using Farnaut.Models;

namespace Farnaut.Services;

// One non-interactive PowerShell process per named agent session. The command channel
// uses redirected stdin. Each output pipe has its own end marker, even without a newline.
public sealed class ShellSessions : IDisposable
{
    private const string Driver = """
        [Console]::InputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $farnautReader = [Console]::In
        [Console]::SetIn([IO.TextReader]::Null)
        while ($null -ne ($farnautLine = $farnautReader.ReadLine())) {
            $farnautRequest = Microsoft.PowerShell.Utility\ConvertFrom-Json -InputObject $farnautLine
            $farnautOk = $false
            try {
                . {
                    . ([scriptblock]::Create($farnautRequest.script))
                    $farnautOk = $?
                } | Out-Default
            } catch {
                [Console]::Error.WriteLine($_.Exception.Message)
            }
            $farnautEnd = $farnautRequest.id + [int](!$farnautOk)
            [Console]::Out.Write($farnautEnd)
            [Console]::Error.Write($farnautEnd)
        }
        """;

    private sealed class Session(Process process)
    {
        public Process Process { get; } = process;
        public bool Busy;
        public long LastUse;
        public void Stop()
        {
            try { if (!Process.HasExited) Process.Kill(entireProcessTree: true); }
            catch (Exception ex) when (ex is InvalidOperationException or System.ComponentModel.Win32Exception) { }
        }
    }

    private readonly Dictionary<string, Session> _sessions = new(StringComparer.Ordinal);
    private readonly Timer _timer;
    private readonly CancellationToken _stop;
    private readonly ShellService _shell;
    private readonly FarnautConfig _config;

    public ShellSessions(ShellService shell, FarnautConfig config, IHostApplicationLifetime lifetime)
    {
        _shell = shell;
        _config = config;
        _stop = lifetime.ApplicationStopping;
        _timer = new Timer(_ => Reap(false), null, 30000, 30000);
    }

    private void Reap(bool all)
    {
        lock (_sessions)
        {
            foreach (var (name, session) in _sessions.ToArray())
                if (all || (!session.Busy && (session.Process.HasExited || Environment.TickCount64 - session.LastUse >= 600000)))
                    Remove(name, session);
        }
    }

    private void Remove(string name, Session session)
    {
        _sessions.Remove(name);
        session.Stop();
        session.Process.Dispose();
    }

    private Session Acquire(string name)
    {
        lock (_sessions)
        {
            Reap(false);
            if (!_sessions.TryGetValue(name, out var session))
            {
                if (_sessions.Count >= 4) throw new InvalidOperationException("Four PowerShell sessions are active.");
                var start = new ProcessStartInfo
                {
                    FileName = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                    WorkingDirectory = _shell.WorkingDirectory(null),
                    UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                    StandardInputEncoding = new UTF8Encoding(false),
                    StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
                };
                foreach (var arg in new[] { "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", Driver })
                    start.ArgumentList.Add(arg);
                session = new Session(Process.Start(start)!);
                _sessions.Add(name, session);
            }
            if (session.Busy) throw new InvalidOperationException("This PowerShell session is busy.");
            session.Busy = true;
            return session;
        }
    }

    private static async Task<int?> ReadAsync(StreamReader reader, string marker, ShellService.Output output)
    {
        char[] chunk = new char[4096 + marker.Length];
        int kept = 0;
        while (true)
        {
            var n = await reader.ReadAsync(chunk.AsMemory(kept));
            if (n == 0)
            {
                output.Append(chunk.AsSpan(0, kept));
                return null;
            }
            var length = kept + n;
            int pos = chunk.AsSpan(0, length).IndexOf(marker);
            if (pos >= 0 && pos + marker.Length < length)
            {
                output.Append(chunk.AsSpan(0, pos));
                return chunk[pos + marker.Length] == '0' ? 0 : 1;
            }
            kept = Math.Min(length, marker.Length);
            output.Append(chunk.AsSpan(0, length - kept));
            Array.Copy(chunk, length - kept, chunk, 0, kept);
        }
    }

    public async Task<ShellExecResponse> ExecuteAsync(SessionCommand req, CancellationToken aborted)
    {
        if (!_config.EnableTerminal || !Environment.UserInteractive)
            throw new UnauthorizedAccessException("Enable the interactive terminal in the Windows tray.");
        _shell.CheckCommand("powershell");
        if (req.Session is not { Length: >= 1 and <= 64 } ||
            !req.Session.All(c => char.IsAsciiLetterOrDigit(c) || c is '_' or '-' or '.') ||
            string.IsNullOrWhiteSpace(req.Script) || req.Script.Length > 65536 || req.TimeoutMs is < 1000 or > 120000)
            throw new ArgumentException("Use a short session name (letters, digits, ._-), a script and a timeout of 1..120s.");
        var session = Acquire(req.Session);
        var process = session.Process;
        var id = Guid.NewGuid().ToString("N");
        var sw = Stopwatch.StartNew();
        var stdout = new ShellService.Output();
        var stderr = new ShellService.Output();
        bool reuse = false;
        using var limit = CancellationTokenSource.CreateLinkedTokenSource(aborted, _stop);
        limit.CancelAfter(req.TimeoutMs);
        try
        {
            using var cancel = limit.Token.Register(session.Stop);
            await process.StandardInput.WriteLineAsync(JsonSerializer.Serialize(new { id, script = req.Script }));
            var codes = await Task.WhenAll(ReadAsync(process.StandardOutput, id, stdout),
                ReadAsync(process.StandardError, id, stderr)).WaitAsync(limit.Token);
            if (codes[0] == null) await process.WaitForExitAsync(limit.Token);
            limit.Token.ThrowIfCancellationRequested();
            var code = codes[0] ?? process.ExitCode;
            reuse = codes[0] != null && codes[1] == code;
            return new(code == 0, id, code, stdout.ToString(), stderr.ToString(), sw.ElapsedMilliseconds,
                false, stdout.Truncated || stderr.Truncated);
        }
        catch (Exception) when (limit.IsCancellationRequested)
        {
            aborted.ThrowIfCancellationRequested();
            return new(false, id, -1, "", "PowerShell session terminated.", sw.ElapsedMilliseconds, true);
        }
        finally
        {
            lock (_sessions)
            {
                if (!reuse) Remove(req.Session, session);
                else
                {
                    session.Busy = false;
                    session.LastUse = Environment.TickCount64;
                }
            }
        }
    }

    public void Dispose()
    {
        _timer.Dispose();
        Reap(true);
    }
}
