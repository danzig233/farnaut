using Farnaut.Services;

namespace Farnaut;

internal sealed class AgentNotesWindow : Form
{
    private readonly Icon _planet;
    private const int FadeInMs = 200, SlideMs = 230, IdleMs = 4000, FadeOutMs = 320;
    private double _initialOpacity;
    private long _lastId;
    private AgentTasks.Note? _current, _outgoing;
    private readonly System.Windows.Forms.Timer _animation = new() { Interval = 16 };
    private long _start;
    private Point? _drag;
    private bool _placed;
    private int Px(int value) => (int)Math.Round(value * DeviceDpi / 96.0);

    public AgentNotesWindow(Icon planet)
    {
        _planet = planet;
        Text = "Farnaut agent notes";
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        ShowInTaskbar = false;
        TopMost = true;
        DoubleBuffered = true;
        BackColor = Brand.Space;
        ResizeRedraw = true;
        AutoScaleMode = AutoScaleMode.Dpi;
        _animation.Tick += (_, _) => Animate();
    }

    private void Animate()
    {
        long elapsed = Environment.TickCount64 - _start;
        if (elapsed >= IdleMs + FadeOutMs)
        {
            Dismiss();
            return;
        }
        if (elapsed >= IdleMs)
        {
            _animation.Interval = 16;
            Opacity = 1 - (elapsed - IdleMs) / (double)FadeOutMs;
            return;
        }
        if (_initialOpacity < 1)
            Opacity = _initialOpacity + (1 - _initialOpacity) * Math.Min(1, elapsed / (double)FadeInMs);
        if (_outgoing != null)
        {
            if (elapsed >= SlideMs) _outgoing = null;
            Invalidate();
        }
        // Sleep through the stationary part of the notification.
        if (_outgoing == null && Opacity >= 1)
            _animation.Interval = (int)(IdleMs - elapsed);
    }

    private void Dismiss()
    {
        _animation.Stop();
        Hide();
        _current = _outgoing = null;
        _drag = null;
    }

    protected override bool ShowWithoutActivation => true;
    protected override CreateParams CreateParams
    {
        get
        {
            var p = base.CreateParams;
            p.ExStyle |= 0x08000000 | 0x80; // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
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
        // Polling the same note after fade-out must not bring it back.
        if (next.Id == _lastId) return;
        _lastId = next.Id;
        _outgoing = _current;
        _current = next;
        _start = Environment.TickCount64;
        if (!Visible) Opacity = 0;
        _initialOpacity = Opacity;
        _animation.Interval = 16;
        _animation.Start();
        Invalidate();
        if (Visible) return;
        if (!_placed || !Screen.AllScreens.Any(s => s.WorkingArea.Contains(Location)))
        {
            var area = Screen.PrimaryScreen!.WorkingArea;
            ClientSize = new(Px(344), Px(100));
            Location = new(area.Right - Width - Px(16), area.Bottom - Height - Px(16));
            _placed = true;
        }
        Show();
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        if (e.Button != MouseButtons.Left || e.Y >= Px(36)) return;
        _drag = e.Location;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        if (_drag is Point offset && e.Button == MouseButtons.Left)
            Location = Cursor.Position - new Size(offset);
    }

    protected override void OnMouseUp(MouseEventArgs e) => _drag = null;

    protected override void Dispose(bool disposing)
    {
        if (disposing) _animation.Dispose();
        base.Dispose(disposing);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        using var line = new Pen(Color.FromArgb(55, 76, 85));

        using var title = new Font("Segoe UI", 9, FontStyle.Bold);
        using var body = new Font("Segoe UI", 10);
        const TextFormatFlags style = TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding;
        g.DrawRectangle(line, 0, 0, Width - 1, Height - 1);
        g.DrawIcon(_planet, new Rectangle(Px(11), Px(6), Px(24), Px(24)));
        TextRenderer.DrawText(g, "FARNAUT", title, new Point(Px(42), Px(9)), Brand.Ivory, style);
        g.DrawLine(line, 0, Px(36), Width, Px(36));
        if (_current == null) return;
        int h = Height - Px(36);
        g.SetClip(new Rectangle(1, Px(37), Width - 2, h - 2));
        double progress = Math.Min(1, (Environment.TickCount64 - _start) / (double)SlideMs);
        int offset = _outgoing == null ? 0 : (int)(h * (1 - progress * progress * (3 - 2 * progress)));
        void Draw(string text, int dy)
        {
            var bounds = new Rectangle(Px(14), Px(36) + dy, Width - Px(28), h);
            TextRenderer.DrawText(g, text, body, bounds, Brand.Ivory, style | TextFormatFlags.WordBreak |
                TextFormatFlags.EndEllipsis | TextFormatFlags.VerticalCenter | TextFormatFlags.PreserveGraphicsClipping);
        }
        if (_outgoing != null) Draw(_outgoing.Text, offset - h);
        Draw(_current.Text, offset);
    }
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
