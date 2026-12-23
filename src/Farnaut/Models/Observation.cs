namespace Farnaut.Models;

// The client acknowledges only observations it actually received. A missing baseline
// always means "give me the complete view", including after a controller restart.
public sealed record Observation(string? Find = null, int Limit = 16, string? Session = null,
    string? Since = null, bool Web = false, string Mode = "text", string? Target = null,
    CaptureArea? Area = null, int? Quality = null, int? MaxSide = null, string? Hwnd = null);
