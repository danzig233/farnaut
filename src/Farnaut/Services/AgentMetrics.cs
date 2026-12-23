using System.Diagnostics;

namespace Farnaut.Services;

// Durations and byte counts only. No per-action history, window names or contents.
public sealed class AgentMetrics
{
    public sealed class Counter
    {
        private long _count, _ticks, _bytes;
        public void Record(long start, int bytes = 0)
        {
            Interlocked.Add(ref _ticks, Stopwatch.GetTimestamp() - start);
            Interlocked.Add(ref _bytes, bytes);
            Interlocked.Increment(ref _count);
        }

        public object Snapshot()
        {
            long count = Interlocked.Read(ref _count);
            return new { count, meanMs = Math.Round(Interlocked.Read(ref _ticks) * 1000d /
                Stopwatch.Frequency / Math.Max(1, count), 2), bytes = Interlocked.Read(ref _bytes) };
        }
    }

    public Counter Capture { get; } = new();
    public Counter Encode { get; } = new();
    public Counter StreamWrite { get; } = new();
    public Counter Action { get; } = new();
    public object Snapshot() => new { capture = Capture.Snapshot(), encode = Encode.Snapshot(),
        streamWrite = StreamWrite.Snapshot(), action = Action.Snapshot() };
}
