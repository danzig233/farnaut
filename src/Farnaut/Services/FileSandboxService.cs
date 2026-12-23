using Farnaut.Configuration;
using Farnaut.Models;
namespace Farnaut.Services;
/// <summary>
/// A file sandbox service that restricts file operations to specified root directories.
/// Rejects any paths that attempt to escape the sandbox (e.g., ../).
/// </summary>
public sealed class FileSandboxService
{
    private readonly string[] _roots;
    public FileSandboxService(FarnautConfig config)
    {
        // Normalize all root paths and ensure directories exist
        _roots = config.WorkingDirs
            .Select(d =>
            {
                var full = Path.GetFullPath(d);
                if (!Directory.Exists(full))
                    Directory.CreateDirectory(full);
                return full.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            })
            .ToArray();
    }
    // ── Path Resolution and Validation ──────────────────────────────────
    /// <summary>
    /// Resolves the rootId and relative path into an absolute path, ensuring it stays within the corresponding root directory.
    /// </summary>
    private string ResolvePath(int rootId, string relativePath, bool allowRoot = false)
    {
        if (rootId < 0 || rootId >= _roots.Length)
            throw new ArgumentOutOfRangeException(
                nameof(rootId), $"Invalid rootId {rootId}. Available: 0..{_roots.Length - 1}");
        var root = _roots[rootId];
        var normalized = relativePath.Replace('/', Path.DirectorySeparatorChar);
        if (normalized.StartsWith(@"\\") || normalized.Contains(':'))
            throw new UnauthorizedAccessException();
        normalized = normalized.TrimStart(Path.DirectorySeparatorChar);
        var fullPath = Path.TrimEndingDirectorySeparator(Path.GetFullPath(normalized.Length == 0 ? "." : normalized, root));
        if (fullPath.Equals(Path.TrimEndingDirectorySeparator(root), StringComparison.OrdinalIgnoreCase))
        {
            if (allowRoot) return fullPath;
            throw new UnauthorizedAccessException("Cannot modify the configured root.");
        }
        if (!fullPath.StartsWith(root, StringComparison.OrdinalIgnoreCase))
            throw new UnauthorizedAccessException();
        var current = root;
        foreach (var part in fullPath[root.Length..].Split(Path.DirectorySeparatorChar))
        {
            current = Path.Combine(current, part);
            try
            {
                if (File.GetAttributes(current).HasFlag(FileAttributes.ReparsePoint))
                    throw new UnauthorizedAccessException("Links are not allowed in file paths.");
            }
            catch (FileNotFoundException) { break; }
            catch (DirectoryNotFoundException) { break; }
        }
        return fullPath;
    }
    // ── List ────────────────────────────────────────────
    public FsListResponse List(int rootId, string path)
    {
        var fullPath = ResolvePath(rootId, path, allowRoot: true);
        if (!Directory.Exists(fullPath))
            throw new DirectoryNotFoundException($"Directory not found: {path}");
        var dir = new DirectoryInfo(fullPath);
        var entries = dir.EnumerateFileSystemInfos()
            .Select(e => new FsEntry(
                Name:  e.Name,
                Type:  e is DirectoryInfo ? "dir" : "file",
                Size:  e is FileInfo fi ? fi.Length : 0,
                Mtime: e.LastWriteTimeUtc.ToString("O")))
            .ToArray();
        return new FsListResponse(entries);
    }
    // ── Read ────────────────────────────────────────────
    public FsReadResponse Read(int rootId, string path)
    {
        var fullPath = ResolvePath(rootId, path);
        if (!File.Exists(fullPath))
            throw new FileNotFoundException($"File not found: {path}");
        var bytes = File.ReadAllBytes(fullPath);
        return new FsReadResponse("base64", Convert.ToBase64String(bytes));
    }
    // ── Write ───────────────────────────────────────────
    public void Write(int rootId, string path, string data, bool overwrite)
    {
        var fullPath = ResolvePath(rootId, path);
        if (!overwrite && File.Exists(fullPath))
            throw new IOException($"File already exists: {path}. Set overwrite=true to replace.");
        // Ensure parent directory exists
        var parentDir = Path.GetDirectoryName(fullPath);
        if (parentDir != null && !Directory.Exists(parentDir))
            Directory.CreateDirectory(parentDir);
        var bytes = Convert.FromBase64String(data);
        File.WriteAllBytes(fullPath, bytes);
    }
    // ── Mkdir ───────────────────────────────────────────
    public void Mkdir(int rootId, string path)
    {
        var fullPath = ResolvePath(rootId, path);
        Directory.CreateDirectory(fullPath);
    }
    // ── Delete ──────────────────────────────────────────
    public void Delete(int rootId, string path, bool recursive)
    {
        var fullPath = ResolvePath(rootId, path);
        if (Directory.Exists(fullPath))
        {
            if (!recursive)
                throw new IOException(
                    $"Path is a directory. Set recursive=true to delete: {path}");
            Directory.Delete(fullPath, true);
        }
        else if (File.Exists(fullPath))
        {
            File.Delete(fullPath);
        }
        else
        {
            throw new FileNotFoundException($"Path not found: {path}");
        }
    }
    // ── Move ────────────────────────────────────────────
    public void MoveEntry(int rootId, string from, string to, bool overwrite)
    {
        var srcPath = ResolvePath(rootId, from);
        var dstPath = ResolvePath(rootId, to);
        if (File.Exists(srcPath))
        {
            if (!overwrite && File.Exists(dstPath))
                throw new IOException($"Destination already exists: {to}");
            var dstDir = Path.GetDirectoryName(dstPath);
            if (dstDir != null && !Directory.Exists(dstDir))
                Directory.CreateDirectory(dstDir);
            File.Move(srcPath, dstPath, overwrite);
        }
        else if (Directory.Exists(srcPath))
        {
            if (srcPath.Equals(dstPath, StringComparison.OrdinalIgnoreCase) ||
                srcPath.StartsWith(dstPath + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) ||
                dstPath.StartsWith(srcPath + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                throw new IOException("Source and destination directories must not overlap.");
            if (Directory.Exists(dstPath))
            {
                if (!overwrite)
                    throw new IOException($"Destination directory already exists: {to}");
                Directory.Delete(dstPath, true);
            }
            Directory.Move(srcPath, dstPath);
        }
        else
        {
            throw new FileNotFoundException($"Source not found: {from}");
        }
    }
}
