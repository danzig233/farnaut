using System.Diagnostics;
using System.Net;
using System.Security.Principal;
using Farnaut.Configuration;
using Farnaut.Endpoints;
using Farnaut.Middleware;
using Farnaut.Services;
using Microsoft.Extensions.Hosting.WindowsServices;

namespace Farnaut;

internal static class Program
{
    internal static bool Elevated { get; } = new WindowsPrincipal(WindowsIdentity.GetCurrent())
        .IsInRole(WindowsBuiltInRole.Administrator);

    // A launch from pwsh can put its bundled modules ahead of the Windows PowerShell
    // 5.1 modules. Keep custom paths. Each pwsh child adds its own built-ins at startup.
    private static void RemoveInheritedPwshModules()
    {
        var inherited = Environment.GetEnvironmentVariable("PSModulePath");
        if (string.IsNullOrEmpty(inherited)) return;
        static bool IsPwshBundle(string entry)
        {
            var path = Path.TrimEndingDirectorySeparator(entry.Trim());
            return Path.IsPathFullyQualified(path) && path[1] == ':'
                && Path.GetFileName(path).Equals("Modules", StringComparison.OrdinalIgnoreCase)
                && File.Exists(Path.Combine(path, "..", "pwsh.exe"));
        }
        var filtered = string.Join(Path.PathSeparator,
            inherited.Split(Path.PathSeparator).Where(path => !IsPwshBundle(path)));
        if (filtered != inherited)
            Environment.SetEnvironmentVariable("PSModulePath", filtered);
    }

    [STAThread]
    private static int Main(string[] args)
    {
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        var headless = WindowsServiceHelpers.IsWindowsService() || args.Contains("--console");
        try
        {
            if (!headless)
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
            }
            var (config, path) = FarnautConfig.Load(args, headless);
            if (!Elevated && (args.Contains("--admin") || (!headless && config.RunAsAdministrator)))
            {
                var launch = new ProcessStartInfo(Environment.ProcessPath!) { UseShellExecute = true, Verb = "runas" };
                foreach (var arg in args.Where(arg => arg != "--setup")) launch.ArgumentList.Add(arg);
                Process.Start(launch)?.Dispose();
                return 0;
            }

            RemoveInheritedPwshModules();
            var ip = IPAddress.Parse(config.ListenIp);
            var control = new DesktopControl();
            using var cert = FarnautConfig.GetCertificate(ip, path, args.Contains("--tls"));
            WebApplication Build()
            {
                var builder = WebApplication.CreateBuilder(new WebApplicationOptions
                {
                    ContentRootPath = AppContext.BaseDirectory,
                    Args = []
                });
                builder.Host.UseWindowsService();
                builder.WebHost.ConfigureKestrel(k => k.Listen(ip, config.Port, listener =>
                {
                    if (cert != null) listener.UseHttps(cert);
                }));
                builder.Services.AddSingleton(config);
                builder.Services.AddSingleton(control);
                builder.Services.AddSingleton<AgentPointer>();
                builder.Services.AddSingleton<AgentTasks>();
                builder.Services.AddSingleton<AgentMetrics>();
                builder.Services.AddSingleton<VisualService>();
                builder.Logging.AddFilter("Microsoft.AspNetCore.Hosting.Diagnostics", LogLevel.Warning);
                builder.Services.AddSingleton<HealthMetricsService>();
                builder.Services.AddSingleton<EnvironmentService>();
                builder.Services.AddSingleton<AutomationService>();
                builder.Services.AddSingleton<ScreenCaptureService>();
                builder.Services.AddSingleton<ScreenVideoService>();
                builder.Services.AddSingleton<InputInjectionService>();
                builder.Services.AddSingleton<WindowManagementService>();
                builder.Services.AddSingleton<FileSandboxService>();
                builder.Services.AddSingleton<ShellService>();
                builder.Services.AddSingleton<ShellSessions>();

                var app = builder.Build();
                app.UseMiddleware<MetricsMiddleware>();
                app.UseMiddleware<ApiKeyAuthMiddleware>();
                app.Use(AgentEndpoints.TrackTask);
                app.Use(DesktopContext.Attach);
                app.MapAgentEndpoints();
                app.UseWebSockets(new WebSocketOptions { KeepAliveInterval = TimeSpan.FromSeconds(20), KeepAliveTimeout = TimeSpan.FromSeconds(15) });
                app.MapHealthEndpoints();
                app.MapScreenEndpoints();
                app.MapInputEndpoints();
                app.MapWindowEndpoints();
                app.MapFileSystemEndpoints();
                app.MapShellEndpoints();
                return app;
            }

            if (headless) Build().Run();
            else
            {
                using var tray = new TrayApplicationContext(Build, config, path,
                    cert?.GetCertHashString(System.Security.Cryptography.HashAlgorithmName.SHA256), control);
                Application.Run(tray);
            }
            return 0;
        }
        catch (OperationCanceledException) { return 0; }
        catch (Exception ex)
        {
            if (headless) Console.Error.WriteLine(ex.Message);
            else MessageBox.Show(ex.Message, "Farnaut", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
