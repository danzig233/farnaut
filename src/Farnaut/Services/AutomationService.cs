using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Automation;
using Farnaut.Models;
using Farnaut.Native;
using Microsoft.Extensions.Caching.Memory;

namespace Farnaut.Services;

internal sealed record ControlKey(int Pid, string RuntimeId, string AutomationId, string Role);
internal sealed record ControlState(ControlKey Key, string Name, Rectangle Bounds, bool Enabled, bool Focused,
    string Op, bool? Selected, string? Check, string? Expansion, string? Group);
internal sealed record ControlRow(ControlState State, string? Reference);
internal sealed record ControlView(WindowStamp Window, List<ControlRow> Rows, Dictionary<string, object> Result);

public sealed class AutomationService : IDisposable
{
    private readonly MemoryCache _targets = new(new MemoryCacheOptions { SizeLimit = 2048 });
    private readonly MemoryCache _baselines = new(new MemoryCacheOptions { SizeLimit = 64 });
    private readonly ConcurrentDictionary<nint, byte> _busy = new();
    private readonly SemaphoreSlim _slots = new(4);
    private int _serial = Random.Shared.Next(10000, 999999);
    private sealed record Target(WindowStamp Window, ControlState State);
    private sealed record Item(ControlState State, AutomationElement Element);
    private sealed record Snapshot(WindowStamp Window, List<Item> Items, bool More);
    private sealed record Baseline(WindowStamp Window, string? Find, int Limit, bool Web, string Id, List<ControlRow> Rows);

    // A provider call can block inside COM beyond the scan deadline. Keep the worker
    // occupied until it actually returns, but release the HTTP request and input gate.
    private async Task<T> Bounded<T>(Func<CancellationToken, T> work, CancellationToken token, int timeout = 2500)
    {
        var hwnd = User32.GetForegroundWindow();
        if (!_slots.Wait(0)) throw new TimeoutException("UI Automation workers busy.");
        if (!_busy.TryAdd(hwnd, 0))
        {
            _slots.Release();
            throw new TimeoutException("This window is still handling a UI request.");
        }
        using var stop = CancellationTokenSource.CreateLinkedTokenSource(token);
        var cancel = stop.Token;
        var task = Task.Run(() =>
        {
            try
            {
                cancel.ThrowIfCancellationRequested();
                if (User32.GetForegroundWindow() != hwnd) throw Stale();
                return work(cancel);
            }
            finally { _busy.TryRemove(hwnd, out _); _slots.Release(); }
        });
        try { return await task.WaitAsync(TimeSpan.FromMilliseconds(timeout), token); }
        finally
        {
            stop.Cancel();
            if (!task.IsCompletedSuccessfully)
                _ = task.ContinueWith(t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);
        }
    }

    private static CacheRequest Properties()
    {
        var cache = new CacheRequest();
        foreach (var property in new[] { AutomationElement.ControlTypeProperty, AutomationElement.AutomationIdProperty,
            AutomationElement.NameProperty, AutomationElement.ProcessIdProperty, AutomationElement.IsOffscreenProperty,
            AutomationElement.IsPasswordProperty, AutomationElement.IsEnabledProperty, AutomationElement.HasKeyboardFocusProperty,
            AutomationElement.IsInvokePatternAvailableProperty, AutomationElement.IsTogglePatternAvailableProperty,
            AutomationElement.IsSelectionItemPatternAvailableProperty, AutomationElement.IsValuePatternAvailableProperty,
            AutomationElement.BoundingRectangleProperty, ValuePattern.IsReadOnlyProperty,
            SelectionItemPattern.IsSelectedProperty, TogglePattern.ToggleStateProperty,
            ExpandCollapsePattern.ExpandCollapseStateProperty })
            cache.Add(property);
        return cache;
    }

    private static object Cached(AutomationElement e, AutomationProperty property) =>
        e.GetCachedPropertyValue(property, true);

    private static ControlState DescribeElement(AutomationElement e, string role, string? group)
    {
        var cur = e.Cached;
        var rect = cur.BoundingRectangle;
        var bounds = rect.IsEmpty ? Rectangle.Empty :
            Rectangle.FromLTRB((int)rect.Left, (int)rect.Top, (int)rect.Right, (int)rect.Bottom);
        var selected = Cached(e, SelectionItemPattern.IsSelectedProperty) as bool?;
        var check = (Cached(e, TogglePattern.ToggleStateProperty) as ToggleState?)?.ToString();
        var expansion = (Cached(e, ExpandCollapsePattern.ExpandCollapseStateProperty) as ExpandCollapseState?)?.ToString();
        var op = "read";
        if (role is "Edit" or "ComboBox" && Cached(e, AutomationElement.IsValuePatternAvailableProperty) is true &&
            Cached(e, ValuePattern.IsReadOnlyProperty) is not true) op = "type";
        else if (Cached(e, AutomationElement.IsInvokePatternAvailableProperty) is true ||
            Cached(e, AutomationElement.IsTogglePatternAvailableProperty) is true ||
            Cached(e, AutomationElement.IsSelectionItemPatternAvailableProperty) is true ||
            expansion is "Expanded" or "Collapsed") op = "click";
        var key = new ControlKey(cur.ProcessId, string.Join(".", e.GetRuntimeId() ?? []), cur.AutomationId ?? "", role);
        return new(key, cur.Name ?? "", bounds, cur.IsEnabled, cur.HasKeyboardFocus, op, selected, check, expansion, group);
    }

    private static Snapshot Scan(string? find, int limit, CancellationToken token, Target? target = null, bool web = false)
    {
        var window = WindowStamp.Read();
        if (!Environment.UserInteractive || window.Handle == 0) throw new InvalidOperationException("No foreground desktop.");
        if (target != null && target.Window != window) throw Stale();
        var clock = Stopwatch.StartNew();
        var cache = Properties();
        var walker = TreeWalker.ControlViewWalker;
        var root = AutomationElement.FromHandle(window.Handle);
        var items = new List<Item>();
        int visited = 0;
        bool partial = false;

        bool Visit(AutomationElement parent, int depth, bool inDocument, string? group)
        {
            if (depth > 32) { partial = true; return true; }
            for (var e = walker.GetFirstChild(parent, cache); e != null; e = walker.GetNextSibling(e, cache))
            {
                token.ThrowIfCancellationRequested();
                if (++visited > 400 || clock.ElapsedMilliseconds > 1500) return false;
                var cur = e.Cached;
                if (cur.IsPassword) continue;
                var role = cur.ControlType.ProgrammaticName.Split('.').Last();
                var document = inDocument || role == "Document";
                if (!cur.IsOffscreen && (!web || document) &&
                    (find == null || (cur.Name ?? "").Contains(find, StringComparison.OrdinalIgnoreCase)))
                {
                    var state = DescribeElement(e, role, group);
                    if ((state.Op != "read" || role is "Edit" or "ComboBox" or "Text" or "StatusBar" or "ProgressBar" ||
                        state.Selected != null || state.Check != null || state.Expansion != null) &&
                        (state.Op != "read" || state.Name.Length > 0 || role is "Edit" or "ProgressBar") &&
                        (target == null || target.State.Key == state.Key))
                    {
                        if (items.Count == limit) return false;
                        items.Add(new(state, e));
                        if (target != null) return false;
                    }
                }
                string? nextGroup = role == "Group" && !string.IsNullOrEmpty(cur.Name) ? Brief(cur.Name, 32) : group;
                if (role is not ("Edit" or "Text") && !Visit(e, depth + 1, document, nextGroup)) return false;
            }
            return true;
        }

        bool complete = Visit(root, 0, false, null);
        token.ThrowIfCancellationRequested();
        if (WindowStamp.Read() != window) throw Stale();
        return new(window, items, !complete || partial);
    }

    private static InvalidOperationException Stale() =>
        new("Window or control changed, unavailable or expired. Run farnaut observe --full again.");

    internal static string Brief(string input, int limit) =>
        string.Concat(input.EnumerateRunes().Take(limit).Select(r => Rune.IsControl(r) ? " " : r.ToString()));

    private static Dictionary<string, object> Json(ControlRow row)
    {
        var s = row.State;
        var result = new Dictionary<string, object>
        {
            ["role"] = s.Key.Role, ["name"] = Brief(s.Name, 48), ["enabled"] = s.Enabled, ["focused"] = s.Focused
        };
        if (s.Selected.HasValue) result["selected"] = s.Selected.Value;
        if (s.Check != null) result["checked"] = s.Check == "Indeterminate" ? "mixed" : s.Check == "On";
        if (s.Expansion != null) result["expansion"] = s.Expansion;
        if (s.Group != null) result["group"] = s.Group;
        if (row.Reference != null) result[s.Op] = row.Reference;
        return result;
    }

    private ControlView Describe(Snapshot snap, Observation request)
    {
        var result = new Dictionary<string, object> { ["hwnd"] = $"0x{snap.Window.Handle:X8}", ["more"] = snap.More };
        var session = request.Session;
        var ambiguous = snap.Items.GroupBy(i => i.State.Key)
            .Where(g => g.Key.RuntimeId.Length == 0 || g.Count() > 1).Select(g => g.Key).ToHashSet();
        var reliable = !snap.More && ambiguous.Count == 0;
        var old = session == null ? null : _baselines.Get<Baseline>(session);
        bool diff = reliable && old != null && old.Id == request.Since && old.Window == snap.Window &&
            old.Find == request.Find && old.Limit == request.Limit && old.Web == request.Web;
        var previous = old?.Window == snap.Window ? old.Rows.ToDictionary(r => r.State.Key) : [];
        var rows = new List<ControlRow>();
        var added = new List<object>();
        var changed = new List<object>();
        foreach (var item in snap.Items)
        {
            var s = item.State;
            previous.Remove(s.Key, out var prev);
            string? id = null;
            if (s.Enabled && s.Op != "read" && !ambiguous.Contains(s.Key))
            {
                var target = new Target(snap.Window, s);
                id = _targets.Get<string>(target);
                if (id == null || _targets.Get(id) == null)
                {
                    id = $"@{Interlocked.Increment(ref _serial)}";
                    var options = new MemoryCacheEntryOptions().SetSize(1).SetAbsoluteExpiration(TimeSpan.FromMinutes(2));
                    _targets.Set(id, target, options);
                    _targets.Set(target, id, options);
                }
            }
            var row = new ControlRow(s, id);
            rows.Add(row);
            if (!diff) continue;
            if (prev == null) added.Add(Json(row));
            else if (prev != row) changed.Add(new { before = Json(prev), after = Json(row) });
        }
        if (diff)
        {
            result["delta"] = true;
            if (added.Count > 0) result["added"] = added;
            if (changed.Count > 0) result["changed"] = changed;
            if (previous.Count > 0) result["removed"] = previous.Values.Select(Json).ToList();
        }
        else
        {
            result["title"] = Brief(User32.GetWindowTextString(snap.Window.Handle), 64);
            result["controls"] = rows.Select(Json).ToList();
        }
        if (session != null)
        {
            if (!reliable) _baselines.Remove(session);
            else
            {
                var id = Guid.NewGuid().ToString("N");
                _baselines.Set(session, new Baseline(snap.Window, request.Find, request.Limit, request.Web, id, rows),
                    new MemoryCacheEntryOptions().SetSize(1).SetAbsoluteExpiration(TimeSpan.FromSeconds(90)));
                result["baseline"] = id;
            }
        }
        return new(snap.Window, rows, result);
    }

    internal async Task<ControlView> ObserveAsync(Observation req, CancellationToken token)
    {
        var snapshot = await Bounded(t => Scan(req.Find, req.Limit, t, web: req.Web), token);
        return Describe(snapshot, req);
    }

    public async Task<object?> WaitAsync(string? find, int timeout, CancellationToken token, bool gone = false)
    {
        var clock = Stopwatch.StartNew();
        Snapshot? last = null;
        var owner = User32.GetForegroundWindow();
        long since = 0;
        while (clock.ElapsedMilliseconds < timeout)
        {
            var current = await Bounded(t => Scan(find, find == null ? 40 : 8, t), token,
                Math.Clamp(timeout - (int)clock.ElapsedMilliseconds, 1, 2500));
            if (find != null)
            {
                if (gone)
                {
                    if (owner != current.Window.Handle) throw Stale();
                    if (current.Items.Count == 0 && !current.More) return new { ok = true, gone = true };
                }
                else if (current.Items.Any(i => i.State.Enabled)) return Describe(current, new()).Result;
            }
            else
            {
                if (last == null || last.Window != current.Window ||
                    !last.Items.Select(i => i.State).SequenceEqual(current.Items.Select(i => i.State)))
                    since = clock.ElapsedMilliseconds;
                else if (clock.ElapsedMilliseconds - since >= 400)
                    return new { ok = true, stable = true, partial = current.More };
                last = current;
            }
            await Task.Delay(150, token);
        }
        return null;
    }

    private Item Resolve(string id, CancellationToken token)
    {
        if (!_targets.TryGetValue<Target>(id, out var target) || target == null) throw Stale();
        var item = Scan(null, 1, token, target).Items.SingleOrDefault();
        if (item == null || !item.State.Enabled || item.State.Name != target.State.Name ||
            item.State.Bounds != target.State.Bounds || item.State.Op != target.State.Op ||
            item.State.Selected != target.State.Selected || item.State.Check != target.State.Check ||
            item.State.Expansion != target.State.Expansion) throw Stale();
        return item;
    }

    internal Task<Rectangle> LocateAsync(string id, CancellationToken token) =>
        Bounded(t => Resolve(id, t).State.Bounds, token);

    internal Task<Rectangle> FocusedBoundsAsync(CancellationToken token) => Bounded(_ =>
    {
        var element = AutomationElement.FocusedElement;
        if (element == null || element.Current.IsPassword || element.Current.IsOffscreen) return Rectangle.Empty;
        var rect = element.Current.BoundingRectangle;
        return rect.IsEmpty ? Rectangle.Empty : new Rectangle((int)rect.X, (int)rect.Y, (int)rect.Width, (int)rect.Height);
    }, token, 450);

    public Task<nint> ActAsync(InputAction action, Action dispatch, CancellationToken token) => Bounded(t =>
    {
        var hwnd = User32.GetForegroundWindow();
        var item = Resolve(action.Target!, t);
        if (action.Type != item.State.Op) throw new InvalidOperationException($"This control requires {item.State.Op}.");
        var element = item.Element;
        Action perform;
        if (action.Type == "type")
        {
            if (element.GetCurrentPattern(ValuePattern.Pattern) is not ValuePattern field || field.Current.IsReadOnly)
                throw new InvalidOperationException("This control is read-only.");
            perform = () => field.SetValue(action.Text!);
        }
        else if (element.TryGetCurrentPattern(InvokePattern.Pattern, out var invoke))
            perform = ((InvokePattern)invoke).Invoke;
        else if (element.TryGetCurrentPattern(TogglePattern.Pattern, out var toggle))
            perform = ((TogglePattern)toggle).Toggle;
        else if (element.TryGetCurrentPattern(SelectionItemPattern.Pattern, out var select))
            perform = ((SelectionItemPattern)select).Select;
        else if (element.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out var expand))
        {
            var pattern = (ExpandCollapsePattern)expand;
            perform = item.State.Expansion == "Expanded" ? pattern.Collapse : pattern.Expand;
        }
        else throw Stale();
        if (element.Current.IsPassword || element.Current.IsOffscreen || !element.Current.IsEnabled ||
            User32.GetForegroundWindow() != hwnd) throw Stale();
        t.ThrowIfCancellationRequested();
        dispatch();
        t.ThrowIfCancellationRequested();
        perform();
        return hwnd;
    }, token);

    public static bool ProviderError(Exception error) => error is ElementNotAvailableException
        or ElementNotEnabledException or COMException or NotSupportedException or UnauthorizedAccessException;

    public void Dispose() { _targets.Dispose(); _baselines.Dispose(); }
}
