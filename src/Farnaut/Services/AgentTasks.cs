using System.Text;
using System.Text.Json.Serialization;

namespace Farnaut.Services;

// The model owns completion. A gap between commands can be a long reasoning step.
internal sealed class AgentTasks
{
    private const int Limit = 128;
    private readonly HashSet<string> _sessions = new(StringComparer.Ordinal);
    private readonly Queue<Note> _notes = new();
    private bool _showNotes;
    private long _sequence;
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    internal sealed record Note(long Id, DateTime Time, string Text);

    public int Count { get { lock (_sessions) return _sessions.Count; } }

    public static bool Valid(string? session) => session is { Length: 64 } &&
        session.All(char.IsAsciiHexDigitLower);

    public void ShowNotes(bool enabled)
    {
        lock (_sessions)
        {
            _showNotes = enabled;
            if (!enabled) _notes.Clear();
        }
    }

    // Optional display metadata must never change whether an operation executes.
    public void AppendNote(string? encoded)
    {
        if (string.IsNullOrEmpty(encoded) || encoded.Length > 512) return;
        lock (_sessions)
        {
            if (!_showNotes || _sessions.Count == 0) return;
            string text;
            try { text = StrictUtf8.GetString(Convert.FromBase64String(encoded)).Trim(); }
            catch (Exception ex) when (ex is FormatException or DecoderFallbackException) { return; }
            if (text.Length == 0 || text.EnumerateRunes().Count() > 96 ||
                text.Any(c => char.IsControl(c) || c is '\u2028' or '\u2029' or >= '\u202A' and <= '\u202E'
                    or >= '\u2066' and <= '\u2069')) return;
            if (_notes.Count == 32) _notes.Dequeue();
            _notes.Enqueue(new(++_sequence, DateTime.Now, text));
        }
    }

    public Note? Latest { get { lock (_sessions) return _notes.LastOrDefault(); } }

    public Note[]? ReadNotes(long lastSeen)
    {
        lock (_sessions)
            return (_notes.Count == 0 ? 0 : _sequence) == lastSeen ? null : _notes.ToArray();
    }

    public Snapshot? Update(string session, string action, string? note = null)
    {
        lock (_sessions)
        {
            if (action == "start")
            {
                if (_sessions.Count >= Limit && !_sessions.Contains(session)) return null;
                if (_sessions.Count == 0) _notes.Clear();
                _sessions.Add(session);
                AppendNote(note);
            }
            else if (action == "done") _sessions.Remove(session);
            return new(_sessions.Count, _sessions.Contains(session), _showNotes);
        }
    }

    public void Clear()
    {
        lock (_sessions)
        {
            _sessions.Clear();
            _notes.Clear();
        }
    }

    internal sealed record Snapshot(int ActiveTasks, bool SessionActive,
        [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] bool ShowNotes)
    {
        public bool Ok => true;
        public bool CheckedInput => true;
        public string State => ActiveTasks > 0 ? "active" : "idle";
    }
}
