namespace Farnaut.Models;

public sealed record SessionCommand(string Session, string Script, int TimeoutMs = 30000);

// ── Shell Request ───────────────────────────────────────
public sealed record ShellExecRequest(
    string   Command,
    string[]? Args          = null,
    string?  WorkingDir     = null,
    int      TimeoutMs      = 30_000,
    bool     MergeStdErr    = false,
    string?  Stdin          = null);

// ── Shell Response ───────────────────────────────────────
public sealed record ShellExecResponse(
    bool    Ok,
    string  ActionId,
    int     ExitCode,
    string  Stdout,
    string  Stderr,
    long    ElapsedMs,
    bool    TimedOut,
    bool    Truncated = false);
