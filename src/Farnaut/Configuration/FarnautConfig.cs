using System.Net;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text.Json;

namespace Farnaut.Configuration;

public sealed class FarnautConfig
{
    public string ClientId { get; set; } = Environment.MachineName;
    public string ListenIp { get; set; } = "127.0.0.1";
    public int Port { get; set; } = 17171;
    public string ApiKey { get; set; } = "";
    public string[] WorkingDirs { get; set; } = [];
    public string[]? ShellAllowList { get; set; }
    public bool EnableTerminal { get; set; }
    public bool RunAsAdministrator { get; set; }

    private static string? Setting(string key) => Environment.GetEnvironmentVariable("FARNAUT_" + key)
        ?? Environment.GetEnvironmentVariable("CLAWDOS_" + key);

    // Upgrade in place. Keep relative paths, file roots and the original certificate together.
    internal static string DefaultPath(string exe, string local)
    {
        var profile = Path.Combine(local, "Farnaut", "farnaut-config.json");
        string[] candidates = [
            Path.Combine(exe, "Farnaut", "farnaut-config.json"), profile,
            Path.Combine(exe, "Clawdos", "clawdos-config.json"),
            Path.Combine(local, "Clawdos", "clawdos-config.json")
        ];
        return candidates.FirstOrDefault(File.Exists) ?? profile;
    }

    public static (FarnautConfig Config, string Path) Load(string[] args, bool headless)
    {
        var path = Path.GetFullPath(Setting("CONFIG") ?? DefaultPath(AppContext.BaseDirectory,
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData)));
        var directory = Path.GetDirectoryName(path)!;
        var json = new JsonSerializerOptions(JsonSerializerDefaults.Web) { WriteIndented = true };
        var firstLaunch = !File.Exists(path);
        if (firstLaunch)
        {
            Directory.CreateDirectory(directory);
            var defaults = new FarnautConfig
            {
                ApiKey = Convert.ToHexString(RandomNumberGenerator.GetBytes(32)),
                WorkingDirs = [Path.Combine(directory, "Files")]
            };
            using var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            JsonSerializer.Serialize(file, defaults, json);
        }

        if (!headless && (args.Contains("--setup") || (firstLaunch && args.Length == 0)))
            if (!ConnectionDialog.Show(path)) throw new OperationCanceledException();

        var config = JsonSerializer.Deserialize<FarnautConfig>(File.ReadAllText(path), json)
            ?? throw new InvalidDataException($"Invalid configuration in {path}");
        config.ApiKey = Setting("API_KEY") ?? config.ApiKey;
        if (string.IsNullOrWhiteSpace(config.ApiKey) || config.ApiKey == "your-secret-key-here"
            || config.ApiKey.Any(c => c is < '!' or > '~'))
            throw new InvalidDataException($"Set a unique printable ASCII apiKey in {path} or set FARNAUT_API_KEY.");
        config.ListenIp = Setting("LISTEN_IP") ?? config.ListenIp;
        if (int.TryParse(Setting("PORT"), out var port)) config.Port = port;
        var listen = Array.IndexOf(args, "--listen");
        if (listen >= 0)
            config.ListenIp = args.ElementAtOrDefault(listen + 1) ?? throw new ArgumentException("--listen needs an IP address.");
        var ip = IPAddress.Parse(config.ListenIp);
        if (ip.Equals(IPAddress.Any) || ip.Equals(IPAddress.IPv6Any))
            throw new InvalidDataException($"Select one LAN address or 127.0.0.1 in {path}. Wildcard listeners are disabled.");
        config.EnableTerminal |= args.Contains("--terminal");
        return (config, path);
    }

    // A stable certificate for the selected address. Only the public PEM belongs on the controller.
    public static X509Certificate2? GetCertificate(IPAddress ip, string configPath, bool forceTls)
    {
        if (IPAddress.IsLoopback(ip) && !forceTls) return null;
        var directory = Path.GetDirectoryName(configPath)!;
        var address = ip.ToString().Replace(':', '_');
        var prefix = Path.Combine(directory, "farnaut-" + address);
        var legacy = Path.Combine(directory, "clawdos-" + address);
        if (!File.Exists(prefix + ".pfx") && File.Exists(legacy + ".pfx")) prefix = legacy;
        var pfx = prefix + ".pfx";
        if (!File.Exists(pfx))
        {
            using var key = RSA.Create(3072);
            var request = new CertificateRequest("CN=Farnaut", key, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
            var san = new SubjectAlternativeNameBuilder();
            san.AddIpAddress(ip);
            request.CertificateExtensions.Add(san.Build());
            request.CertificateExtensions.Add(new X509BasicConstraintsExtension(false, false, 0, true));
            request.CertificateExtensions.Add(new X509KeyUsageExtension(X509KeyUsageFlags.DigitalSignature | X509KeyUsageFlags.KeyEncipherment, true));
            request.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(new OidCollection { new Oid("1.3.6.1.5.5.7.3.1") }, false));
            request.CertificateExtensions.Add(new X509SubjectKeyIdentifierExtension(request.PublicKey, false));
            using var created = request.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-5), DateTimeOffset.UtcNow.AddYears(1));
            using var stream = new FileStream(pfx, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            stream.Write(created.Export(X509ContentType.Pfx));
        }
        var cert = X509CertificateLoader.LoadPkcs12FromFile(pfx, null, X509KeyStorageFlags.UserKeySet);
        if (cert.NotAfter < DateTime.Now)
        {
            cert.Dispose();
            throw new InvalidOperationException($"Certificate expired. Move {pfx} to a private backup, restart Farnaut and pair again.");
        }
        File.WriteAllText(prefix + ".pem", cert.ExportCertificatePem());
        return cert;
    }
}
