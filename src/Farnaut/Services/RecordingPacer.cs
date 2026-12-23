namespace Farnaut.Services;

// Use transport backpressure, not a network speed test. Reduce quickly, recover gradually.
internal sealed class RecordingPacer
{
    private int _fps = 5;
    private int _fastWrites;
    public int IntervalMs => (1000 + _fps - 1) / _fps;

    public void ObserveWrite(long elapsedMs)
    {
        if (elapsedMs * 5 >= IntervalMs * 4)
        {
            _fps = Math.Max(1, _fps / 2);
            _fastWrites = 0;
        }
        else if (elapsedMs * 3 > IntervalMs) _fastWrites = 0;
        else if (++_fastWrites >= Math.Max(_fps, 3))
        {
            _fps = Math.Min(8, _fps + 1);
            _fastWrites = 0;
        }
    }
}
