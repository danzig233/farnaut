using System.Drawing.Drawing2D;
using Farnaut.Native;

namespace Farnaut;

internal static class Brand
{
    internal static readonly Color Space = Color.FromArgb(16, 28, 35);
    internal static readonly Color Ivory = Color.FromArgb(250, 242, 220);
    internal static readonly Color Orange = Color.FromArgb(255, 103, 46);

    // The tray, setup dialog and executable share the same multi-resolution artwork.
    public static Icon Icon(bool active = false)
    {
        using var stream = typeof(Brand).Assembly.GetManifestResourceStream("Farnaut.ico")!;
        using var planet = new Icon(stream, 64, 64);
        if (!active) return (Icon)planet.Clone();

        using var bitmap = planet.ToBitmap();
        using (var graphics = Graphics.FromImage(bitmap))
        using (var rim = new SolidBrush(Space))
        using (var green = new SolidBrush(Color.FromArgb(0, 235, 139)))
        {
            graphics.SmoothingMode = SmoothingMode.AntiAlias;
            graphics.FillEllipse(rim, 31, 31, 33, 33);
            graphics.FillEllipse(green, 35, 35, 25, 25);
        }
        var handle = bitmap.GetHicon();
        try
        {
            using var icon = System.Drawing.Icon.FromHandle(handle);
            return (Icon)icon.Clone();
        }
        finally { User32.DestroyIcon(handle); }
    }
}
