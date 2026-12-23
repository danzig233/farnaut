using Farnaut.Models;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using Farnaut.Native;
using Microsoft.Extensions.Caching.Memory;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using MapFlags = Vortice.Direct3D11.MapFlags;
namespace Farnaut.Services;
/// <summary>
/// Screen capture service. Prioritizes DXGI Desktop Duplication, with GDI as a fallback.
/// </summary>
public sealed class ScreenCaptureService(AgentMetrics metrics) : IDisposable
{
    private static readonly Lazy<ImageCodecInfo> JpegEncoder = new(() =>
        ImageCodecInfo.GetImageEncoders().First(e => e.FormatID == ImageFormat.Jpeg.Guid));
    private readonly object _lock = new();
    private readonly MemoryCache _frames = new(new MemoryCacheOptions { SizeLimit = 256 });
    private sealed record Frame(DisplayInfo Monitor, DisplayInfo Bounds, Size Size, WindowStamp Window);

    public (byte[] Bytes, Size Size, string Frame)? Snapshot(DisplayInfo monitor, DisplayInfo bounds,
        string format, int? quality, int? maxSide)
    {
        var window = WindowStamp.Read();
        var size = bounds.Fit(maxSide);
        var bytes = Capture(bounds, format, quality ?? 75, size);
        if (bytes == null) return null;
        return (bytes, size, Register(monitor, bounds, size, window));
    }

    internal string Register(DisplayInfo monitor, DisplayInfo bounds, Size size, WindowStamp window)
    {
        var id = Guid.NewGuid().ToString("N")[..12];
        if (window.Handle == 0 || WindowStamp.Read() != window) return "";
        _frames.Set(id, new Frame(monitor, bounds, size, window), new MemoryCacheEntryOptions()
            .SetSize(1).SetAbsoluteExpiration(TimeSpan.FromMinutes(2)));
        return id;
    }

    public InputAction MapFrame(InputAction action)
    {
        if (action.Frame == null) return action;
        if (!_frames.TryGetValue<Frame>(action.Frame, out var frame) || frame == null ||
            Desktop.Displays().ElementAtOrDefault(frame.Monitor.Index) != frame.Monitor ||
            WindowStamp.Read() != frame.Window)
            throw new InvalidOperationException("Screenshot expired, focus or display changed. Take a new screenshot.");
        if (action.Target != null || action.Type is not ("click" or "move" or "scroll" or "drag"))
            throw new ArgumentException("Use --from with pixel coordinates.");
        if (action.Type == "drag")
        {
            var start = frame.Bounds.Map(frame.Size, action.FromX, action.FromY);
            var end = frame.Bounds.Map(frame.Size, action.ToX, action.ToY);
            return action with { FromX = start.X, FromY = start.Y, ToX = end.X, ToY = end.Y };
        }
        var point = frame.Bounds.Map(frame.Size, action.X, action.Y);
        return action with { X = point.X, Y = point.Y };
    }
    // DXGI resources (lazily initialized)
    private ID3D11Device?          _device;
    private ID3D11DeviceContext?    _context;
    private IDXGIOutputDuplication? _duplication;
    private bool _dxgiInitialized;
    private bool _dxgiFailed;
    // ── Common Interface ─────────────────────────────────────────
    /// <summary>Capture the current desktop, returning a PNG or JPEG byte stream</summary>
    public byte[]? Capture(DisplayInfo display, string format, int quality, Size size, bool video = false)
    {
        using var bitmap = Grab(display, video);
        if (bitmap == null) return null;
        DrawCursor(bitmap, display);
        if (size == bitmap.Size) return EncodeBitmap(bitmap, format, quality);
        using var scaled = Scale(bitmap, size);
        return EncodeBitmap(scaled, format, quality);
    }

    internal Bitmap? Grab(DisplayInfo display, bool video = false)
    {
        long start = System.Diagnostics.Stopwatch.GetTimestamp();
        // Streaming already has a frame clock. Don't wait for DXGI on a stationary desktop.
        var fullScreen = Screen.AllScreens.Length == 1 && Screen.PrimaryScreen?.Bounds ==
            new Rectangle(display.X, display.Y, display.Width, display.Height);
        var bitmap = fullScreen ? TryCaptureDxgi(video ? 0 : 50) : null;
        if (bitmap != null && (bitmap.Width != display.Width || bitmap.Height != display.Height))
        {
            bitmap.Dispose();
            bitmap = null;
        }

        // Fallback GDI
        bitmap ??= TryCaptureGdi(display);

        metrics.Capture.Record(start);
        return bitmap;
    }

    internal static Bitmap Scale(Bitmap bitmap, Size size)
    {
        var scaled = new Bitmap(size.Width, size.Height, PixelFormat.Format24bppRgb);
        using (var g = Graphics.FromImage(scaled))
        {
            g.InterpolationMode = System.Drawing.Drawing2D.InterpolationMode.HighQualityBilinear;
            g.PixelOffsetMode = System.Drawing.Drawing2D.PixelOffsetMode.Half;
            g.DrawImage(bitmap, new Rectangle(Point.Empty, size));
        }
        return scaled;
    }

    private static void DrawCursor(Bitmap bitmap, DisplayInfo display)
    {
        try
        {
            var cursorInfo = new User32.CURSORINFO { cbSize = Marshal.SizeOf<User32.CURSORINFO>() };
            if (User32.GetCursorInfo(ref cursorInfo) && (cursorInfo.flags & User32.CURSOR_SHOWING) == User32.CURSOR_SHOWING)
            {
                if (User32.GetIconInfo(cursorInfo.hCursor, out var iconInfo))
                {
                    try
                    {
                        using var icon = Icon.FromHandle(cursorInfo.hCursor);
                        using var g = Graphics.FromImage(bitmap);
                        g.DrawIcon(icon, cursorInfo.ptScreenPos.x - display.X - iconInfo.xHotspot, cursorInfo.ptScreenPos.y - display.Y - iconInfo.yHotspot);
                    }
                    finally
                    {
                        if (iconInfo.hbmMask != IntPtr.Zero) Gdi32.DeleteObject(iconInfo.hbmMask);
                        if (iconInfo.hbmColor != IntPtr.Zero) Gdi32.DeleteObject(iconInfo.hbmColor);
                    }
                }
            }
        }
        catch
        {
            // Ignore cursor drawing errors
        }
    }

    // ── DXGI Desktop Duplication ─────────────────────────
    private Bitmap? TryCaptureDxgi(int waitMs)
    {
        lock (_lock)
        {
            try
            {
                EnsureDxgiInitialized();
                if (_dxgiFailed || _duplication is null || _device is null || _context is null)
                    return null;
                var hr = _duplication.AcquireNextFrame(waitMs,
                    out var frameInfo, out var desktopResource);
                if (hr.Failure)
                {
                    // Reinitialize when timeout or access is lost
                    if (hr == Vortice.DXGI.ResultCode.WaitTimeout)
                        return null;
                    ResetDxgi();
                    return null;
                }

                try
                {
                    using (desktopResource)
                    {
                        using var srcTexture = desktopResource.QueryInterface<ID3D11Texture2D>();
                        var desc = srcTexture.Description;
                        // Create a CPU-readable staging texture
                        var stagingDesc = new Texture2DDescription
                        {
                            Width             = desc.Width,
                            Height            = desc.Height,
                            MipLevels         = 1,
                            ArraySize         = 1,
                            Format            = desc.Format,
                            SampleDescription = new SampleDescription(1, 0),
                            Usage             = ResourceUsage.Staging,
                            BindFlags         = BindFlags.None,
                            CPUAccessFlags    = CpuAccessFlags.Read,
                            MiscFlags         = ResourceOptionFlags.None
                        };
                        using var staging = _device.CreateTexture2D(stagingDesc);
                        _context.CopyResource(staging, srcTexture);
                        // Map to CPU memory
                        var mapped = _context.Map(staging, 0, MapMode.Read, MapFlags.None);
                        try
                        {
                            var bitmap = new Bitmap((int)desc.Width, (int)desc.Height,
                                PixelFormat.Format32bppArgb);
                            var bmpData = bitmap.LockBits(
                                new Rectangle(0, 0, bitmap.Width, bitmap.Height),
                                ImageLockMode.WriteOnly,
                                PixelFormat.Format32bppArgb);
                            try
                            {
                                // Copy row by row (mapped.RowPitch may differ from bmpData.Stride)
                                for (int y = 0; y < bitmap.Height; y++)
                                unsafe
                                {
                                    var src = mapped.DataPointer + y * mapped.RowPitch;
                                    var dst = bmpData.Scan0 + y * bmpData.Stride;
                                    Buffer.MemoryCopy(
                                        (void*)src, (void*)dst,
                                        bmpData.Stride, bitmap.Width * 4);
                                }
                            }
                            finally
                            {
                                bitmap.UnlockBits(bmpData);
                            }
                            return bitmap;
                        }
                        finally
                        {
                            _context.Unmap(staging, 0);
                        }
                    }
                }
                finally
                {
                    _duplication.ReleaseFrame();
                }
            }
            catch
            {
                ResetDxgi();
                return null;
            }
        }
    }
    private void EnsureDxgiInitialized()
    {
        if (_dxgiInitialized) return;
        _dxgiInitialized = true;
        try
        {
            DXGI.CreateDXGIFactory1(out IDXGIFactory1? factory);
            if (factory is null) { _dxgiFailed = true; return; }
            using (factory)
            {
                factory.EnumAdapters1(0, out var adapter);
                if (adapter is null) { _dxgiFailed = true; return; }
                using (adapter)
                {
                    D3D11.D3D11CreateDevice(
                        adapter,
                        DriverType.Unknown,
                        DeviceCreationFlags.BgraSupport,
                        new[] { FeatureLevel.Level_11_0 },
                        out _device,
                        out _context);
                    if (_device is null) { _dxgiFailed = true; return; }
                    adapter.EnumOutputs(0, out var output);
                    if (output is null) { _dxgiFailed = true; return; }
                    using var output1 = output.QueryInterface<IDXGIOutput1>();
                    output.Dispose();
                    _duplication = output1.DuplicateOutput(_device);
                }
            }
        }
        catch
        {
            _dxgiFailed = true;
        }
    }
    private void ResetDxgi()
    {
        _duplication?.Dispose(); _duplication = null;
        _context?.Dispose();     _context = null;
        _device?.Dispose();      _device = null;
        _dxgiInitialized = false;
        _dxgiFailed = false;
    }
    // ── GDI Fallback ────────────────────────────────────
    private static Bitmap? TryCaptureGdi(DisplayInfo display)
    {
        Bitmap? bitmap = null;
        try
        {
            var w = display.Width;
            var h = display.Height;
            if (w <= 0 || h <= 0) return null;
            bitmap = new Bitmap(w, h, PixelFormat.Format32bppArgb);
            using var g = Graphics.FromImage(bitmap);
            g.CopyFromScreen(display.X, display.Y, 0, 0, new Size(w, h), CopyPixelOperation.SourceCopy);
            return bitmap;
        }
        catch
        {
            bitmap?.Dispose();
            return null;
        }
    }
    // ── Image Encoding ────────────────────────────────────────
    internal byte[] EncodeBitmap(Bitmap bmp, string format, int quality)
    {
        long start = System.Diagnostics.Stopwatch.GetTimestamp();
        using var ms = new MemoryStream();
        if (format.Equals("jpg", StringComparison.OrdinalIgnoreCase) ||
            format.Equals("jpeg", StringComparison.OrdinalIgnoreCase))
        {
            using var encParams = new EncoderParameters(1)
            {
                Param = { [0] = new EncoderParameter(Encoder.Quality, Math.Clamp(quality, 1, 100)) }
            };
            bmp.Save(ms, JpegEncoder.Value, encParams);
        }
        else
        {
            bmp.Save(ms, ImageFormat.Png);
        }
        var bytes = ms.ToArray();
        metrics.Encode.Record(start, bytes.Length);
        return bytes;
    }
    public void Dispose()
    {
        _frames.Dispose();
        lock (_lock) { ResetDxgi(); }
    }
}
