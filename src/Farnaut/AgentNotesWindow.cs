using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.Runtime.InteropServices;
using Farnaut.Services;

namespace Farnaut;

internal sealed class AgentNotesWindow : Form
{
    private readonly Bitmap _planet;
    private readonly FontFamily _latin = new("Segoe UI");
    private readonly FontFamily _cjk;
    private const int FadeInMs = 200, SlideMs = 150, IdleMs = 4000, FadeOutMs = 320;
    private readonly System.Windows.Forms.Timer _animation = new() { Interval = 16 };
    private long _start, _lastId;
    private byte _alpha, _initialAlpha;
    private string _current = "", _visible = "", _outgoing = "";
    private int[] _starts = [];
    private Point? _drag;
    private bool _placed;
    private int Px(int value) => (int)Math.Round(value * DeviceDpi / 96.0);

    public AgentNotesWindow(Icon planet)
    {
        _planet = planet.ToBitmap();
        try { _cjk = new FontFamily("Microsoft YaHei UI"); }
        catch (ArgumentException) { _cjk = new FontFamily("Segoe UI"); }
        Text = "Farnaut agent notes";
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        ShowInTaskbar = false;
        TopMost = true;
        AutoScaleMode = AutoScaleMode.Dpi;
        _animation.Tick += (_, _) => Animate();
        DpiChanged += (_, _) => BeginInvoke(() => { if (Visible && !IsDisposed) Animate(); });
    }

    private void Animate()
    {
        long elapsed = Environment.TickCount64 - _start;
        if (elapsed >= IdleMs + FadeOutMs || _starts.Length == 0)
        {
            Dismiss();
            return;
        }
        _alpha = elapsed < IdleMs
            ? (byte)(_initialAlpha + (255 - _initialAlpha) * Math.Min(1, elapsed / (double)FadeInMs))
            : (byte)(255 * (1 - (elapsed - IdleMs) / (double)FadeOutMs));

        // Reveal graphemes, not UTF-16 units. Long notes catch up within a second.
        int duration = Math.Min(950, _starts.Length * 28);
        int count = Math.Min(_starts.Length, 1 + (int)(elapsed * _starts.Length / duration));
        _visible = count == _starts.Length ? _current : _current[.._starts[count]];
        if (elapsed >= SlideMs) _outgoing = "";
        float transition = _outgoing.Length == 0 ? 1 : (float)elapsed / SlideMs;
        DrawLayer(transition);
        _animation.Interval = _visible == _current && _alpha == 255 && elapsed < IdleMs
            ? (int)(IdleMs - elapsed) : 16;
    }

    private void Dismiss()
    {
        _animation.Stop();
        Hide();
        _current = _visible = _outgoing = "";
        _starts = [];
        _drag = null;
    }

    protected override bool ShowWithoutActivation => true;
    protected override CreateParams CreateParams
    {
        get
        {
            var p = base.CreateParams;
            p.ExStyle |= 0x08000000 | 0x80 | 0x80000; // NOACTIVATE | TOOLWINDOW | LAYERED
            return p;
        }
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == 0x21) { m.Result = 3; return; } // MA_NOACTIVATE
        base.WndProc(ref m);
    }

    public void RefreshNotes(AgentTasks? active)
    {
        var next = active?.Latest;
        if (next == null)
        {
            _lastId = 0;
            if (Visible) Dismiss();
            return;
        }
        if (next.Id == _lastId) return;
        _lastId = next.Id;
        _outgoing = _visible;
        _current = next.Text;
        _starts = StringInfo.ParseCombiningCharacters(_current);
        _start = Environment.TickCount64;
        _initialAlpha = Visible ? _alpha : (byte)0;
        if (!_placed || !Screen.AllScreens.Any(s => s.WorkingArea.Contains(Location)))
        {
            var area = Screen.PrimaryScreen!.WorkingArea;
            ClientSize = new(Px(400), Px(180));
            Location = new(area.Right - Width - Px(16), area.Bottom - Height - Px(16));
            _placed = true;
        }
        Animate();
        if (!Visible) Show();
        _animation.Start();
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        if (e.Button == MouseButtons.Left) _drag = e.Location;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        if (_drag is Point offset && e.Button == MouseButtons.Left)
            Location = Cursor.Position - new Size(offset);
    }

    protected override void OnMouseUp(MouseEventArgs e) => _drag = null;

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            _animation.Dispose();
            _latin.Dispose();
            _cjk.Dispose();
            _planet.Dispose();
        }
        base.Dispose(disposing);
    }

    private void DrawLayer(float transition)
    {
        using var bitmap = new Bitmap(Width, Height, PixelFormat.Format32bppPArgb);
        using (var g = Graphics.FromImage(bitmap))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            float scale = DeviceDpi / 96f;
            g.ScaleTransform(scale, scale);
            using var format = (StringFormat)StringFormat.GenericTypographic.Clone();
            format.Trimming = StringTrimming.EllipsisCharacter;
            format.FormatFlags = StringFormatFlags.LineLimit;
            var family = _current.Any(c => c >= '\u3000') ? _cjk : _latin;
            using var font = new Font(family, 18f, FontStyle.Regular, GraphicsUnit.Pixel);
            // Lay out the full message once per frame, so the first line stays
            // anchored as the next line begins typing.
            var height = g.MeasureString(_current, font, 340, format).Height;
            float top = 180 - Math.Clamp(height, 27, 162) - 9;
            g.DrawImage(_planet, new Rectangle(3, (int)top - 4, 36, 36));

            void Draw(string text, float y, float opacity)
            {
                if (opacity <= 0 || text.Length == 0) return;
                using var path = new GraphicsPath();
                path.AddString(text, family, (int)FontStyle.Regular, 18f,
                    new RectangleF(47, y, 340, 166), format);
                using var shadow = new Pen(Color.FromArgb((int)(70 * opacity), 5, 14, 18), 5f) { LineJoin = LineJoin.Round };
                using var rim = new Pen(Color.FromArgb((int)(235 * opacity), Brand.Space), 2.8f) { LineJoin = LineJoin.Round };
                using var ink = new SolidBrush(Color.FromArgb((int)(255 * opacity), 255, 251, 240));
                g.DrawPath(shadow, path);
                g.DrawPath(rim, path);
                g.FillPath(ink, path);
            }
            Draw(_outgoing, top - transition * 14, 1 - transition);
            Draw(_visible, top + (1 - transition) * 10, transition);
        }
        Present(bitmap, _alpha);
    }

    // Per-pixel alpha preserves antialiased edges and passes clicks through the empty background.
    private void Present(Bitmap bitmap, byte alpha)
    {
        var dc = CreateCompatibleDC(0);
        if (dc == 0) return;
        nint handle = 0, old = 0;
        try
        {
            handle = bitmap.GetHbitmap(Color.FromArgb(0));
            old = SelectObject(dc, handle);
            var origin = Point.Empty;
            var size = bitmap.Size;
            var location = Location;
            var blend = new Blend { Alpha = alpha, Format = 1 }; // AC_SRC_ALPHA
            UpdateLayeredWindow(Handle, 0, ref location, ref size, dc, ref origin, 0, ref blend, 2);
        }
        finally
        {
            if (old != 0) SelectObject(dc, old);
            if (handle != 0) Native.Gdi32.DeleteObject(handle);
            DeleteDC(dc);
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Blend { public byte Op, Flags, Alpha, Format; }
    [DllImport("gdi32.dll")] private static extern nint CreateCompatibleDC(nint source);
    [DllImport("gdi32.dll")] private static extern nint SelectObject(nint dc, nint obj);
    [DllImport("gdi32.dll")] private static extern bool DeleteDC(nint dc);
    [DllImport("user32.dll")]
    private static extern bool UpdateLayeredWindow(nint hwnd, nint dst, ref Point position, ref Size size,
        nint source, ref Point offset, uint key, ref Blend blend, uint flags);
}

internal sealed class AgentHistoryWindow : Form
{
    private readonly ListBox _rows = new() { Dock = DockStyle.Fill, BorderStyle = BorderStyle.None,
        BackColor = Brand.Space, ForeColor = Brand.Ivory, HorizontalScrollbar = true, IntegralHeight = false };
    private long _last;

    public AgentHistoryWindow()
    {
        Text = "Farnaut · Agent history";
        ClientSize = new(600, 360);
        Padding = new Padding(14);
        BackColor = Brand.Space;
        StartPosition = FormStartPosition.CenterScreen;
        Controls.Add(_rows);
        Controls.Add(new Label
        {
            Dock = DockStyle.Top, Height = 34, ForeColor = Brand.Orange,
            Text = "FARNAUT     /     AGENT HISTORY"
        });
        ShowIcon = false;
    }

    public void RefreshNotes(AgentTasks tasks)
    {
        var notes = tasks.ReadNotes(_last);
        if (notes == null) return;
        _last = notes.LastOrDefault()?.Id ?? 0;
        _rows.BeginUpdate();
        _rows.Items.Clear();
        foreach (var note in notes.Reverse()) _rows.Items.Add($"{note.Time:HH:mm:ss}     {note.Text}");
        _rows.EndUpdate();
    }
}
