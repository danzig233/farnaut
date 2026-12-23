using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Farnaut;

internal static class ConnectionDialog
{
    // Edit only the three UI options. Never write environment overrides back to disk.
    public static bool Show(string path)
    {
        var settings = JsonNode.Parse(File.ReadAllText(path))!.AsObject();
        using var icon = Brand.Icon();
        using var dialog = Create(settings, icon);
        if (dialog.ShowDialog() != DialogResult.OK) return false;
        File.WriteAllText(path, settings.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
        return true;
    }

    private static Form Create(JsonObject settings, Icon icon)
    {
        var dialog = new Form
        {
            Text = "Farnaut  ·  Connection settings", Icon = icon,
            FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterScreen,
            MaximizeBox = false, MinimizeBox = false, AutoScaleDimensions = new SizeF(96, 96),
            AutoScaleMode = AutoScaleMode.Dpi, ClientSize = new Size(500, 412), Font = SystemFonts.MessageBoxFont
        };
        var header = new Panel { Dock = DockStyle.Top, Height = 84, BackColor = Brand.Space };
        header.Paint += (_, e) =>
        {
            var h = header.Height;
            var g = e.Graphics;
            g.DrawIcon(icon, new Rectangle(h / 4, h / 7, h * 2 / 3, h * 2 / 3));
            using var title = new Font("Consolas", h * .36f, FontStyle.Bold, GraphicsUnit.Pixel);
            using var label = new Font("Consolas", h * .17f, GraphicsUnit.Pixel);
            using var orange = new SolidBrush(Brand.Orange);
            using var ivory = new SolidBrush(Brand.Ivory);
            g.DrawString("FARNAUT", title, ivory, h * 1.06f, h * .13f);
            g.DrawString("REMOTE OPERATIONS TERMINAL", label, ivory, h * 1.10f, h * .56f);
            for (var i = 0; i < 3; i++)
                g.FillRectangle(orange, header.Width - h * (.37f + i * .18f), h * .32f, h * .11f, h * .32f);
            g.FillRectangle(orange, 0, h * .95f, header.Width, h * .05f);
        };

        const int width = 452;
        var addresses = NetworkInterface.GetAllNetworkInterfaces()
            .Where(n => n.OperationalStatus == OperationalStatus.Up)
            .SelectMany(n => n.GetIPProperties().UnicastAddresses)
            .Where(a => a.Address.AddressFamily == AddressFamily.InterNetwork)
            .Select(a => a.Address.ToString()).Prepend("127.0.0.1").Distinct().ToArray();
        var listen = new ComboBox { Left = 24, Top = 133, Width = width, DropDownStyle = ComboBoxStyle.DropDownList };
        listen.Items.AddRange(addresses);
        listen.SelectedIndex = Math.Max(0, Array.IndexOf(addresses, (string?)settings["listenIp"]));
        var terminal = new CheckBox { Left = 24, Top = 178, Width = width, Height = 26,
            Text = "Enable interactive terminal", Checked = (bool?)settings["enableTerminal"] ?? false };
        var admin = new CheckBox { Left = 24, Top = 210, Width = width, Height = 26,
            Text = "Ask Windows for administrator access at launch", Checked = (bool?)settings["runAsAdministrator"] ?? false };
        var help = new Label { Left = 24, Top = 252, Width = width, Height = 92, Text =
            "Choose a private IP for HTTPS or 127.0.0.1 for local use.\n" +
            "Anyone with the connection code can run commands with your privileges. Keep it private.\n" +
            "In the tray, select Copy connection code. Then run farnaut connect on your Mac or Linux computer." };
        var save = new Button { Left = 336, Top = 356, Width = 140, Height = 34, Text = "Save and start", DialogResult = DialogResult.OK };
        var cancel = new Button { Left = 226, Top = 356, Width = 100, Height = 34, Text = "Cancel", DialogResult = DialogResult.Cancel };
        if (!SystemInformation.HighContrast)
        {
            dialog.BackColor = Color.FromArgb(249, 247, 239);
            dialog.ForeColor = Brand.Space;
            save.FlatStyle = FlatStyle.Flat;
            save.BackColor = Brand.Orange;
            save.FlatAppearance.BorderSize = 0;
        }
        dialog.Controls.AddRange([header, new Label { Left = 24, Top = 105, Width = width, Text = "Listen on this Windows address" },
            listen, terminal, admin, help, cancel, save]);
        dialog.AcceptButton = save;
        dialog.CancelButton = cancel;
        dialog.FormClosing += (_, _) =>
        {
            if (dialog.DialogResult != DialogResult.OK) return;
            settings["listenIp"] = listen.SelectedItem!.ToString();
            settings["enableTerminal"] = terminal.Checked;
            settings["runAsAdministrator"] = admin.Checked;
        };
        return dialog;
    }
}
