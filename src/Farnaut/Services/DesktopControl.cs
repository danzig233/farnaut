using Farnaut.Native;

namespace Farnaut.Services;

// Only desktop mutations take a lease. Pausing never prevents local inspection.
public sealed class DesktopControl
{
    internal RecentInput Activity { get; } = new();
    private readonly object _sync = new();
    private CancellationTokenSource _generation = new();
    private long _until;
    private int _active;
    private string _position = "";
    private (nint Hwnd, Point Point, long At)? _click;

    public bool Paused { get { lock (_sync) return _generation.IsCancellationRequested; } }
    public string Status
    {
        get
        {
            lock (_sync) return Paused ? "Paused by user" :
                _active > 0 || Environment.TickCount64 < _until ? $"Agent {_position}" : "Ready";
        }
    }

    public CancellationToken Begin()
    {
        lock (_sync)
        {
            if (Paused) throw new InvalidOperationException("Desktop input paused. Resume locally in the Windows tray.");
            _active++;
            return _generation.Token;
        }
    }

    public void End()
    {
        lock (_sync) { _active--; _until = Environment.TickCount64 + 2000; }
    }

    public void Mark(string action, int? x = null, int? y = null)
    {
        lock (_sync)
        {
            _position = x != null ? $"{action} ({x},{y})" : action;
            if (action == "click" && x.HasValue && y.HasValue)
                _click = (User32.GetForegroundWindow(), new(x.Value, y.Value), Environment.TickCount64);
        }
    }

    public Point? RecentClick(nint hwnd)
    {
        lock (_sync) return _click is { } click && click.Hwnd == hwnd &&
            Environment.TickCount64 - click.At < 10000 ? click.Point : null;
    }

    public void Pause()
    {
        lock (_sync)
            _generation.Cancel();
    }

    public void Resume()
    {
        lock (_sync)
        {
            if (!Paused) return;
            _generation.Dispose();
            _generation = new();
            _until = 0;
        }
    }
}
