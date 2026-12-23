namespace Farnaut.Services;

// Only expiry times survive a device notification. Reading a hint never consumes it,
// so concurrent conversations see the same short-lived state.
internal sealed class RecentInput
{
    private long _mouseUntil, _keysUntil;
    private const int LifetimeMs = 5000;

    public void Touch(uint deviceClass, long now)
    {
        if (deviceClass == 0) Interlocked.Exchange(ref _mouseUntil, now + LifetimeMs);
        if (deviceClass == 1) Interlocked.Exchange(ref _keysUntil, now + LifetimeMs);
    }

    public string Hint(long now) => (now < Interlocked.Read(ref _mouseUntil), now < Interlocked.Read(ref _keysUntil)) switch
    {
        (true, true) => " local=both",
        (true, false) => " local=mouse",
        (false, true) => " local=keys",
        _ => ""
    };

    public void Clear()
    {
        Interlocked.Exchange(ref _mouseUntil, 0);
        Interlocked.Exchange(ref _keysUntil, 0);
    }
}
