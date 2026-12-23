using System;
using System.Drawing;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.AspNetCore.Builder;
using Microsoft.Extensions.Logging;
using Farnaut.Configuration;
using Farnaut.Services;

namespace Farnaut
{
    public class TrayApplicationContext : ApplicationContext
    {
        private readonly Func<WebApplication> _appFactory;
        private WebApplication? _app;
        private readonly Icon _normalIcon = Brand.Icon();
        private readonly Icon?[] _orbit = new Icon?[Brand.OrbitFrames];
        private readonly System.Windows.Forms.Timer _animation = new() { Interval = 80 };
        private int _frame;
        private readonly ToolStripMenuItem _notesMenu = new("Show agent notes");
        private AgentHistoryWindow? _history;
        private AgentNotesWindow? _notesWindow;
        private readonly NotifyIcon _trayIcon;
        private readonly ContextMenuStrip _trayMenu;
        private readonly System.Windows.Forms.Timer _trayTimer = new() { Interval = 250 };
        private ScreenVideoService? _video;
        private AgentTasks? _tasks;
        private bool _isRunning = false;
        private readonly Native.LocalControlWindow _local;

        public TrayApplicationContext(Func<WebApplication> appFactory, FarnautConfig config, string configPath,
            string? fingerprint, DesktopControl control)
        {
            _appFactory = appFactory;
            _local = new Native.LocalControlWindow(control);

            _trayMenu = new ContextMenuStrip();
            _trayMenu.Items.Add("Start Service", null, OnStartService);
            _trayMenu.Items.Add("Stop Service", null, OnStopService);
            _animation.Tick += (_, _) => AdvanceOrbit();
            var preference = configPath + ".show-notes";
            _notesMenu.Checked = File.Exists(preference);
            _notesMenu.Click += (_, _) =>
            {
                bool enabled = !_notesMenu.Checked;
                try
                {
                    if (enabled) File.WriteAllText(preference, "");
                    else File.Delete(preference);
                }
                catch (Exception ex)
                {
                    MessageBox.Show(ex.Message, "Farnaut");
                    return;
                }
                _notesMenu.Checked = enabled;
                _tasks?.ShowNotes(enabled);
                UpdateActivity(_tasks?.Count > 0);
            };
            _trayMenu.Items.Add(_notesMenu);
            var history = _trayMenu.Items.Add("Agent history...", null, (_, _) =>
            {
                if (_tasks == null || !_notesMenu.Checked) return;
                if (_history == null || _history.IsDisposed) _history = new AgentHistoryWindow();
                _history.RefreshNotes(_tasks);
                _history.Show();
                _history.Activate();
            });
            history.Enabled = false;
            var resetTasks = _trayMenu.Items.Add("Clear task indicators", null, (_, _) => _tasks?.Clear());
            resetTasks.Available = false;
            var stopVideo = _trayMenu.Items.Add("Stop video", null, (_, _) => _video?.StopAll());
            stopVideo.Available = false;
            var pause = _trayMenu.Items.Add("Pause desktop input", null, (_, _) =>
            {
                if (control.Paused) control.Resume();
                else control.Pause();
            });
            var hints = new ToolStripMenuItem("Share recent input activity (5s)") { Checked = _local.Hints };
            hints.Click += (_, _) =>
            {
                _local.SetHints(!_local.Hints);
                hints.Checked = _local.Hints;
            };
            _trayMenu.Items.Add(hints);
            _trayMenu.Items.Add(new ToolStripSeparator());
            var scheme = fingerprint != null ? "https" : "http";
            var url = new UriBuilder(scheme, config.ListenIp, config.Port).Uri.GetLeftPart(UriPartial.Authority);
            _trayMenu.Items.Add(url).Enabled = false;
            _trayMenu.Items.Add("Copy connection code", null, (_, _) =>
            {
                try
                {
                    var code = System.Text.Json.JsonSerializer.Serialize(new { url, key = config.ApiKey, fingerprint });
                    Clipboard.SetText(code);
                }
                catch (Exception ex) { MessageBox.Show(ex.Message, "Farnaut"); }
            });
            _trayMenu.Items.Add("Open configuration folder", null, (_, _) =>
                System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(Path.GetDirectoryName(configPath)!) { UseShellExecute = true }));
            _trayMenu.Items.Add(config.EnableTerminal ? "Terminal enabled" : "Terminal disabled").Enabled = false;
            _trayMenu.Items.Add("Connection settings...", null, async (_, _) =>
            {
                try
                {
                    if (!ConnectionDialog.Show(configPath)) return;
                    await StopServiceAsync();
                    if (_isRunning) return;
                    System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(Environment.ProcessPath!)
                        { UseShellExecute = true })?.Dispose();
                    Application.Exit();
                }
                catch (Exception ex)
                {
                    MessageBox.Show(ex.Message, "Farnaut", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
            });
            _trayMenu.Items.Add(new ToolStripSeparator());
            _trayMenu.Items.Add("About", null, OnAbout);
            _trayMenu.Items.Add("Exit", null, OnExit);

            _trayIcon = new NotifyIcon
            {
                Text = "Farnaut",
                Icon = _normalIcon,
                ContextMenuStrip = _trayMenu,
                Visible = true
            };

            _trayTimer.Tick += (_, _) =>
            {
                int tasks = _tasks?.Count ?? 0;
                UpdateActivity(tasks > 0);
                history.Enabled = _notesMenu.Checked && _tasks?.Latest != null;
                resetTasks.Available = tasks > 0;
                resetTasks.Text = $"Clear task indicators ({tasks})";
                int count = _video?.ActiveCount ?? 0;
                if (count > 0 && !stopVideo.Available)
                    _trayIcon.ShowBalloonTip(2000, "Farnaut", "Desktop video sharing started. Use Stop video to end it.", ToolTipIcon.Info);
                stopVideo.Available = count > 0;
                stopVideo.Text = $"Stop video ({count})";
                pause.Text = control.Paused ? "Resume desktop input" :
                    "Pause desktop input" + (_local.Hotkey ? " (Ctrl+Alt+Pause)" : " (shortcut unavailable)");
                if (_isRunning)
                {
                    var status = control.Status;
                    if (tasks > 0)
                        status = $"Active ({tasks})" + (status == "Ready" ? "" : $" | {status}");
                    _trayIcon.Text = $"{RunningText} | {status}" + (count > 0 ? " | Sharing video" : "");
                }
            };
            _trayTimer.Start();
            // Start service automatically on startup
            StartServiceAsync().ConfigureAwait(false);
        }

        private void AdvanceOrbit()
        {
            _trayIcon.Icon = _orbit[_frame] ??= Brand.OrbitIcon(_frame);
            _frame = (_frame + 1) % _orbit.Length;
        }

        private void UpdateActivity(bool active)
        {
            if (active && !_animation.Enabled)
            {
                AdvanceOrbit();
                _animation.Start();
            }
            else if (!active && _animation.Enabled)
            {
                _animation.Stop();
                _trayIcon.Icon = _normalIcon;
            }

            if (_history is { IsDisposed: false })
            {
                if (!_notesMenu.Checked || _tasks == null) _history.Close();
                else _history.RefreshNotes(_tasks);
            }
            if (active && _notesMenu.Checked)
            {
                _notesWindow ??= new AgentNotesWindow(_normalIcon);
                _notesWindow.RefreshNotes(_tasks);
            }
            else _notesWindow?.RefreshNotes(null);
        }

        private static string RunningText => Program.Elevated ? "Farnaut - Running (Administrator)" : "Farnaut - Running";

        private async void OnStartService(object? sender, EventArgs e)
        {
            await StartServiceAsync();
        }

        private async Task StartServiceAsync()
        {
            if (_isRunning) return;
            try
            {
                _app = _appFactory();
                var tasks = _app.Services.GetRequiredService<AgentTasks>();
                tasks.ShowNotes(_notesMenu.Checked);
                await _app.StartAsync();
                _video = _app.Services.GetRequiredService<ScreenVideoService>();
                _tasks = tasks;
                _isRunning = true;
                _trayIcon.Text = RunningText;
                _trayMenu.Items[0].Enabled = false; // Start
                _trayMenu.Items[1].Enabled = true;  // Stop
            }
            catch (Exception ex)
            {
                _app?.Logger.LogError(ex, "Failed to start service from tray");
                MessageBox.Show($"Failed to start service: {ex.Message}", "Farnaut Error", MessageBoxButtons.OK, MessageBoxIcon.Error);
                if (_app != null)
                {
                    await _app.DisposeAsync();
                    _app = null;
                }
            }
        }

        private async void OnStopService(object? sender, EventArgs e)
        {
            await StopServiceAsync();
        }

        private async Task StopServiceAsync()
        {
            if (!_isRunning || _app == null) return;
            try
            {
                _video?.StopAll();
                _video = null;
                await _app.StopAsync();
                await _app.DisposeAsync();
                _app = null;
                _isRunning = false;
                _tasks = null;
                UpdateActivity(false);
                _trayIcon.Text = "Farnaut - Stopped";
                _trayMenu.Items[0].Enabled = true;  // Start
                _trayMenu.Items[1].Enabled = false; // Stop
            }
            catch (Exception ex)
            {
                MessageBox.Show($"Failed to stop service: {ex.Message}", "Farnaut Error", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private async void OnExit(object? sender, EventArgs e)
        {
            _trayIcon.Visible = false;
            if (_isRunning)
            {
                await StopServiceAsync();
            }
            Application.Exit();
        }

        private void OnAbout(object? sender, EventArgs e)
        {
            MessageBox.Show($"FARNAUT   /   {HealthMetricsService.Version}\n" +
                "Every machine within reach.\n\n" +
                "An orbiting satellite marks active agent tasks.\n" +
                "Use Stop Service to disconnect this computer.",
                "About Farnaut", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _trayTimer.Dispose();
                _local.Dispose();
                _trayIcon?.Dispose();
                _trayMenu?.Dispose();
                _normalIcon.Dispose();
                _animation.Dispose();
                _history?.Dispose();
                _notesWindow?.Dispose();
                foreach (var icon in _orbit) icon?.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
