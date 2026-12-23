using System.Drawing.Drawing2D;
using Farnaut.Native;

namespace Farnaut;

internal static class Brand
{
    internal static readonly Color Space = Color.FromArgb(16, 28, 35);
    internal static readonly Color Ivory = Color.FromArgb(250, 242, 220);
    internal static readonly Color Orange = Color.FromArgb(255, 103, 46);
    internal const int OrbitFrames = 36;

    public static Icon Icon()
    {
        using var stream = typeof(Brand).Assembly.GetManifestResourceStream("Farnaut.ico")!;
        using var planet = new Icon(stream, 64, 64);
        return (Icon)planet.Clone();
    }

    // Draw the rear arc and satellite before the globe so it occludes both.
    public static Icon OrbitIcon(int frame)
    {
        using var bitmap = new Bitmap(64, 64);
        using (var g = Graphics.FromImage(bitmap))
        using (var rim = new SolidBrush(Space))
        using (var planet = new SolidBrush(Orange))
        using (var light = new SolidBrush(Ivory))
        using (var outline = new Pen(Space, 6))
        using (var orbit = new Pen(Ivory, 2.6f))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TranslateTransform(32, 32);
            g.RotateTransform(-29);
            float angle = MathF.Tau * frame / OrbitFrames;
            float x = 25 * MathF.Cos(angle), y = 14 * MathF.Sin(angle);
            void Satellite()
            {
                g.FillEllipse(rim, x - 8, y - 8, 16, 16);
                g.FillEllipse(light, x - 5.8f, y - 5.8f, 11.6f, 11.6f);
            }

            g.DrawEllipse(outline, -25, -14, 50, 28);
            g.DrawEllipse(orbit, -25, -14, 50, 28);
            if (y < 0) Satellite();
            g.FillEllipse(rim, -20, -20, 40, 40);
            g.FillEllipse(planet, -18, -18, 36, 36);
            g.DrawArc(outline, -25, -14, 50, 28, 0, 180);
            g.DrawArc(orbit, -25, -14, 50, 28, 0, 180);
            if (y >= 0) Satellite();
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
