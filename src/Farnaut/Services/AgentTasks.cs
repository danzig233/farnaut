namespace Farnaut.Services;

// The model owns completion. A gap between commands can be a long reasoning step.
internal sealed class AgentTasks
{
    private const int Limit = 128;
    private readonly HashSet<string> _sessions = new(StringComparer.Ordinal);

    public int Count { get { lock (_sessions) return _sessions.Count; } }

    public static bool Valid(string? session) => session is { Length: 64 } &&
        session.All(char.IsAsciiHexDigitLower);

    public Snapshot? Update(string session, string action)
    {
        lock (_sessions)
        {
            if (action == "start")
            {
                if (_sessions.Count >= Limit && !_sessions.Contains(session)) return null;
                _sessions.Add(session);
            }
            else if (action == "done") _sessions.Remove(session);
            return new(_sessions.Count, _sessions.Contains(session));
        }
    }

    public void Clear()
    {
        lock (_sessions) _sessions.Clear();
    }

    internal sealed record Snapshot(int ActiveTasks, bool SessionActive)
    {
        public bool Ok => true;
        public string State => ActiveTasks > 0 ? "active" : "idle";
    }
}
