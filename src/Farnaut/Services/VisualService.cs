using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using Farnaut.Models;
using Microsoft.Extensions.Caching.Memory;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;
using Windows.Storage.Streams;

namespace Farnaut.Services;

public sealed class VisualService(ScreenCaptureService capture, AutomationService ui, DesktopControl control) : IDisposable
{
    private const int Tile = 64;
    private readonly MemoryCache _previous = new(new MemoryCacheOptions { SizeLimit = 32 });
    private sealed record Baseline(string Id, WindowStamp Window, DisplayInfo Area, int Side, int Quality, ulong[] Tiles);
    private static Rectangle Rect(DisplayInfo d) => new(d.X, d.Y, d.Width, d.Height);

    // Hash unscaled tiles in memory. Skip the cursor overlay so movements do not
    // invalidate the view. Never store images in the baseline.
    private static (ulong[] Tiles, Rectangle Changed) Diff(Bitmap image, ulong[]? previous)
    {
        var data = image.LockBits(new Rectangle(Point.Empty, image.Size), ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        try
        {
            var hashes = new ulong[((data.Width + Tile - 1) / Tile) * ((data.Height + Tile - 1) / Tile)];
            var bytes = new byte[Tile * Tile * 4];
            Span<byte> hash = stackalloc byte[32];
            int index = 0;
            var changed = Rectangle.Empty;
            for (int y = 0; y < data.Height; y += Tile)
            for (int x = 0; x < data.Width; x += Tile)
            {
                var cell = new Rectangle(x, y, Math.Min(Tile, data.Width - x), Math.Min(Tile, data.Height - y));
                int width = cell.Width * 4;
                for (int r = 0; r < cell.Height; r++)
                    Marshal.Copy(data.Scan0 + (y + r) * data.Stride + x * 4, bytes, r * width, width);
                SHA256.HashData(bytes.AsSpan(0, cell.Height * width), hash);
                hashes[index] = BitConverter.ToUInt64(hash);
                if (previous != null && previous[index] != hashes[index])
                    changed = changed.IsEmpty ? cell : Rectangle.Union(changed, cell);
                index++;
            }
            return (hashes, changed);
        }
        finally { image.UnlockBits(data); }
    }

    private static Rectangle Around(Rectangle interest, Rectangle area)
    {
        var r = Rectangle.Intersect(interest, area);
        if (r.Width <= 0 || r.Height <= 0) r = area;
        int w = Math.Min(area.Width, Math.Clamp(r.Width + 220, 480, 960));
        int h = Math.Min(area.Height, Math.Clamp(r.Height + 100, 240, 640));
        int x = Math.Clamp(r.Left + (r.Width - w) / 2, area.Left, area.Right - w);
        int y = Math.Clamp(r.Top + (r.Height - h) / 2, area.Top, area.Bottom - h);
        return new(x, y, w, h);
    }

    private object RealImage(string kind, Bitmap bitmap, DisplayInfo monitor, Rectangle rect,
        WindowStamp window, bool jpeg = false, int quality = 65)
    {
        var src = monitor with { X = rect.X, Y = rect.Y, Width = rect.Width, Height = rect.Height };
        var frame = capture.Register(monitor, src, bitmap.Size, window);
        var format = jpeg ? "jpg" : "png";
        return new { kind, frame, format, rect.X, rect.Y, desktopWidth = rect.Width, desktopHeight = rect.Height,
            bitmap.Width, bitmap.Height, data = capture.EncodeBitmap(bitmap, format, quality) };
    }

    private static bool Usable(Rectangle r) => r.Width > 0 && r.Height > 0;

    internal async Task<object> VisualAsync(Observation req, CancellationToken token)
    {
        if (!Environment.UserInteractive) throw new InvalidOperationException("An interactive desktop is required.");
        if (req.Quality is < 1 or > 100 || req.MaxSide is < 256 or > 1920 ||
            (req.Mode == "ocr" && req.Area?.X == null))
            throw new ArgumentException("Use quality 1..100, max-side 256..1920 and an explicit region for OCR.");
        var window = WindowStamp.Read();
        var screens = Desktop.Displays();
        Rectangle interest = Rectangle.Empty;
        string source = "window";
        if (req.Target != null)
        {
            interest = await ui.LocateAsync(req.Target, token);
            if (!Usable(interest)) throw new InvalidOperationException("Control bounds unavailable.");
            source = "control";
        }
        else if (req.Mode != "ocr")
        {
            if (DesktopContext.IsDialog(window.Handle))
            {
                interest = window.Bounds;
                source = "dialog";
            }
            else
            {
                try { interest = await ui.FocusedBoundsAsync(token); }
                catch (Exception ex) when (ex is TimeoutException or InvalidOperationException || AutomationService.ProviderError(ex)) { }
                if (Usable(interest) && !interest.Contains(window.Bounds)) source = "focus";
                else if (control.RecentClick(window.Handle) is Point p) { interest = new Rectangle(p, new(1, 1)); source = "click"; }
                else interest = Rectangle.Empty;
            }
        }
        var aim = Usable(interest) ? interest : window.Bounds;
        var best = screens.MaxBy(s =>
        {
            var part = Rectangle.Intersect(Rect(s), aim);
            return (long)part.Width * part.Height;
        }) ?? throw new InvalidOperationException("No monitor.");
        var selection = req.Area ?? new CaptureArea(best.Index, null, null, null, null);
        var (monitor, display) = selection.Resolve(screens, selection.X != null)
            ?? throw new ArgumentException("Select an area inside a single monitor.");
        var area = Rect(display);
        if (req.Target != null && !area.IntersectsWith(interest))
            throw new ArgumentException("Control outside capture area. Check the region or observe again.");
        if (window != WindowStamp.Read()) throw new InvalidOperationException("Foreground changed.");
        token.ThrowIfCancellationRequested();
        using var image = capture.Grab(display) ?? throw new InvalidOperationException("Capture failed.");
        if (window != WindowStamp.Read()) throw new InvalidOperationException("Foreground changed.");
        if (req.Mode == "ocr") return await ReadText(image, area, req.Limit, token);
        int side = req.MaxSide ?? 768, quality = req.Quality ?? 65;
        var images = new List<object>();
        var result = new Dictionary<string, object> { ["images"] = images };
        if (req.Session != null)
        {
            var old = _previous.Get<Baseline>(req.Session);
            bool same = old != null && old.Id == req.Since && old.Window == window && old.Area == display &&
                old.Side == side && old.Quality == quality && req.Target == null;
            var (tiles, changed) = Diff(image, same ? old!.Tiles : null);
            var id = Guid.NewGuid().ToString("N");
            _previous.Set(req.Session, new Baseline(id, window, display, side, quality, tiles),
                new MemoryCacheEntryOptions().SetSize(1).SetAbsoluteExpiration(TimeSpan.FromSeconds(90)));
            result["baseline"] = id;
            if (same && (long)changed.Width * changed.Height <= Math.Min(800000, (long)area.Width * area.Height / 2))
            {
                result["delta"] = true;
                if (!changed.IsEmpty)
                {
                    using var crop = image.Clone(changed, PixelFormat.Format32bppArgb);
                    changed.Offset(area.Location);
                    images.Add(RealImage("change", crop, monitor, changed, window));
                }
                return result;
            }
            if (same && !Usable(interest) && !changed.IsEmpty)
            {
                changed.Offset(area.Location);
                interest = changed;
                source = "change";
            }
        }
        if (!interest.IntersectsWith(area)) { interest = window.Bounds; source = "window"; }
        var detail = Around(interest, area);
        var local = detail;
        local.Offset(-area.Left, -area.Top);
        // A small region already fits at native resolution. Never transmit a duplicate.
        if (area != detail)
        {
            using var overview = ScreenCaptureService.Scale(image, display.Fit(side));
            using (var g = Graphics.FromImage(overview))
            using (var border = new Pen(Color.FromArgb(0, 211, 255), 2))
            {
                float sx = (float)overview.Width / area.Width, sy = (float)overview.Height / area.Height;
                g.DrawRectangle(border, local.X * sx, local.Y * sy, local.Width * sx - 1, local.Height * sy - 1);
            }
            images.Add(RealImage("overview", overview, monitor, area, window, true, quality));
        }
        using var fine = image.Clone(local, PixelFormat.Format32bppArgb);
        images.Add(RealImage("detail", fine, monitor, detail, window));
        result["source"] = source;
        return result;
    }

    private static async Task<object> ReadText(Bitmap image, Rectangle area, int limit, CancellationToken token)
    {
        var engine = OcrEngine.TryCreateFromUserProfileLanguages();
        if (engine == null) throw new NotSupportedException("No Windows OCR language available.");
        if (Math.Max(area.Width, area.Height) > OcrEngine.MaxImageDimension)
            throw new ArgumentException($"OCR requires sides up to {OcrEngine.MaxImageDimension} pixels.");
        var pixels = new byte[checked(area.Width * area.Height * 4)];
        var data = image.LockBits(new(Point.Empty, image.Size), ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        try
        {
            for (int y = 0; y < area.Height; y++)
                Marshal.Copy(data.Scan0 + y * data.Stride, pixels, y * area.Width * 4, area.Width * 4);
        }
        finally { image.UnlockBits(data); }
        using var writer = new DataWriter();
        writer.WriteBytes(pixels);
        using var bitmap = SoftwareBitmap.CreateCopyFromBuffer(writer.DetachBuffer(), BitmapPixelFormat.Bgra8,
            area.Width, area.Height, BitmapAlphaMode.Ignore);
        var result = await engine.RecognizeAsync(bitmap).AsTask(token);
        var lines = result.Lines.Take(limit).Select(line => new
        {
            text = AutomationService.Brief(line.Text, 160),
            x = area.X + (int)line.Words.Min(w => w.BoundingRect.Left),
            y = area.Y + (int)line.Words.Min(w => w.BoundingRect.Top)
        }).ToList();
        return new { source = "ocr", language = engine.RecognizerLanguage.LanguageTag, lines, more = lines.Count < result.Lines.Count };
    }

    internal object Layout(ControlView view, int side)
    {
        if (side is < 512 or > 1280) throw new ArgumentException("Use --max-side 512..1280 for layout.");
        var frame = view.Window.Bounds;
        if (!Usable(frame)) throw new InvalidOperationException("No foreground window.");
        float scale = (float)side / Math.Max(frame.Width, frame.Height);
        using var image = new Bitmap(Math.Max(240, (int)(frame.Width * scale)), Math.Max(160, (int)(frame.Height * scale)));
        using var font = new Font("Segoe UI", 13, GraphicsUnit.Pixel);
        using var border = new Pen(Color.FromArgb(170, 186, 203));
        using var active = new Pen(Color.RoyalBlue, 2);
        using var g = Graphics.FromImage(image);
        g.Clear(Color.White);
        var occupied = new List<Rectangle>();
        int skipped = 0;
        foreach (var row in view.Rows.OrderByDescending(r => r.State.Focused).ThenByDescending(r => r.Reference != null))
        {
            var s = row.State;
            var rect = Rectangle.Intersect(frame, s.Bounds);
            if (!Usable(rect)) { skipped++; continue; }
            int x = (int)((rect.Left - frame.Left) * scale), y = (int)((rect.Top - frame.Top) * scale);
            int w = Math.Max(1, (int)(rect.Width * scale)), h = Math.Max(1, (int)(rect.Height * scale));
            var state = s.Check != null ? $"[{s.Check}]" : s.Selected == true ? "[selected]" : s.Expansion;
            string label = $"{row.Reference} {state} {AutomationService.Brief(s.Name, 36)}".Trim();
            if (label.Length == 0) label = s.Key.Role;
            int width = Math.Clamp(TextRenderer.MeasureText(label, font).Width + 10, 56, Math.Min(225, image.Width - 2));
            var tag = new Rectangle(Math.Clamp(x, 1, image.Width - width - 1),
                Math.Clamp(y + (h - 22) / 2, 1, image.Height - 23), width, 22);
            var anchor = new Point(x + w / 2, y + h / 2);
            bool placed = false;
            foreach (int offset in new[] { 0, 24, -24, 48, -48, 72, -72 })
            {
                var candidate = tag;
                candidate.Offset(0, offset);
                if (candidate.Top < 1 || candidate.Bottom >= image.Height || occupied.Any(o => o.IntersectsWith(candidate))) continue;
                tag = candidate;
                placed = true;
                break;
            }
            if (!placed) { skipped++; continue; }
            occupied.Add(tag);
            if (!tag.Contains(anchor)) g.DrawLine(border, anchor, new Point(tag.X, tag.Y + 11));
            g.FillRectangle(s.Focused ? Brushes.LightCyan : row.Reference != null ? Brushes.AliceBlue : Brushes.WhiteSmoke, tag);
            g.DrawRectangle(s.Focused ? active : border, tag);
            TextRenderer.DrawText(g, label, font, Rectangle.Inflate(tag, -2, 0), s.Enabled ? Color.MidnightBlue : Color.Gray,
                TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.VerticalCenter);
        }
        view.Result["images"] = new[] { new { kind = "layout", format = "png", image.Width, image.Height,
            skipped, coordinates = false, data = capture.EncodeBitmap(image, "png", 100) } };
        return view.Result;
    }

    public void Dispose() => _previous.Dispose();
}
