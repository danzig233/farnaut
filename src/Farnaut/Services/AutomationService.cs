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

public sealed class AutomationService(WindowManagementService windows) : IDisposable
{
    private readonly MemoryCache _targets = new(new MemoryCacheOptions { SizeLimit = 2048 });
    private readonly MemoryCache _baselines = new(new MemoryCacheOptions { SizeLimit = 64 });
    private readonly ConcurrentDictionary<nint, byte> _busy = new();
    private readonly SemaphoreSlim _slots = new(4);
    private const uint WmSetText = 0x000C, BmClick = 0x00F5;
    private const uint AbortIfHungOrExited = 0x0002 | 0x0020;
    private int _serial = Random.Shared.Next(10000, 999999);
    private sealed record Target(WindowStamp Window, ControlState State, bool Pinned, bool Web);
    private sealed record Item(ControlState State, AutomationElement Element);
    private sealed record Snapshot(WindowStamp Window, List<Item> Items, bool More);
    private sealed record Baseline(WindowStamp Window, string? Find, int Limit, bool Web, string Id, List<ControlRow> Rows);

    // A provider call can block inside COM beyond the scan deadline. Keep the worker
    // occupied until it actually returns, but release the HTTP request and input gate.
    private async Task<T> Bounded<T>(Func<CancellationToken, T> work, CancellationToken token, int timeout = 2500,
        nint? pinned = null)
    {
        var hwnd = pinned ?? User32.GetForegroundWindow();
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
                if (pinned == null && User32.GetForegroundWindow() != hwnd) throw Stale();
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

    private static Snapshot Scan(string? find, int limit, CancellationToken token, Target? target = null,
        bool web = false, nint? pinned = null, bool verifying = false)
    {
        var window = WindowStamp.Read(pinned);
        if (!Environment.UserInteractive || window.Handle == 0) throw new InvalidOperationException("No foreground desktop.");
        if (target != null && target.Window != window) throw Stale();
        var clock = Stopwatch.StartNew();
        var cache = Properties();
        var walker = TreeWalker.ControlViewWalker;
        var root = AutomationElement.FromHandle(window.Handle);
        var items = new List<Item>();
        int visited = 0;
        bool partial = false;

        bool Visit(AutomationElement parent, int depth, bool inDocument, string? group, string? buttonName = null)
        {
            if (depth > 32) { partial = true; return true; }
            for (var e = walker.GetFirstChild(parent, cache); e != null; e = walker.GetNextSibling(e, cache))
            {
                token.ThrowIfCancellationRequested();
                if (++visited > 400 || clock.ElapsedMilliseconds > 1500) return false;
                var cur = e.Cached;
                if (cur.IsPassword) continue;
                // Explorer can omit ControlType on a container. Keep walking its children.
                var role = cur.ControlType?.ProgrammaticName?.Split('.').Last() ?? "Custom";
                var document = inDocument || role == "Document";
                // WPF exposes a button's caption again as a Text child. Only fold
                // that exact caption during verification, never a sibling label.
                if (buttonName != null && role == "Text" && cur.Name == buttonName) continue;
                string? caption = null;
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
                        if (verifying && role == "Button" && state.Op == "click") caption = state.Name;
                        if (target != null) return false;
                    }
                }
                string? nextGroup = role == "Group" && !string.IsNullOrEmpty(cur.Name) ? Brief(cur.Name, 32) : group;
                if (role is not ("Edit" or "Text") && !Visit(e, depth + 1, document, nextGroup, caption)) return false;
            }
            return true;
        }

        // A browser can have hundreds of toolbar and tab controls before its document.
        // Skip those controls for web-only searches and repeat that scope on dispatch.
        var documentRoot = web ? root.FindFirst(TreeScope.Descendants, new AndCondition(
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document),
            new PropertyCondition(AutomationElement.IsOffscreenProperty, false))) : null;
        bool complete = Visit(documentRoot ?? root, 0, documentRoot != null, null);
        token.ThrowIfCancellationRequested();
        if (WindowStamp.Read(pinned) != window) throw Stale();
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
        if (request.Hwnd != null)
        {
            result["windowBound"] = true;
            // Bind the owner to this snapshot; controllers need not list all windows for each step.
            result["pid"] = snap.Window.Pid;
        }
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
                var target = new Target(snap.Window, s, request.Hwnd != null, request.Web);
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
        nint? pinned = null;
        if (req.Hwnd != null)
        {
            var window = windows.ListWindows().Windows.FirstOrDefault(w =>
                w.Hwnd.Equals(req.Hwnd, StringComparison.OrdinalIgnoreCase) && !w.Minimized);
            if (window == null) throw new ArgumentException("Choose a visible, restored HWND from farnaut windows.");
            pinned = (nint)Convert.ToInt64(window.Hwnd, 16);
        }
        var snapshot = await Bounded(t => Scan(req.Find, req.Limit, t, web: req.Web, pinned: pinned), token, pinned: pinned);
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
            // A timed-out verification can leave its COM call draining. A read-only
            // wait can use its own remaining budget without replaying any input.
            if (_busy.ContainsKey(User32.GetForegroundWindow()))
            {
                await Task.Delay(Math.Clamp(timeout - (int)clock.ElapsedMilliseconds, 1, 25), token);
                continue;
            }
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

    internal sealed record MatchBaseline(nint Hwnd, uint Pid, ControlState? Previous, string? Issue);
    private Task<Snapshot> Sample(string name, nint hwnd, CancellationToken token, int timeout) =>
        Bounded(t => Scan(name, 2, t, pinned: hwnd, verifying: true), token, timeout, hwnd);

    internal async Task<MatchBaseline> BeforeAsync(string name, nint hwnd, CancellationToken token)
    {
        var view = await Sample(name, hwnd, token, 2500);
        var issue = view.Items.Count > 1 ? "ambiguous" : view.More ? "incomplete" :
            view.Items.FirstOrDefault()?.State.Enabled == true ? "alreadyPresent" : null;
        return new(hwnd, view.Window.Pid, view.Items.FirstOrDefault()?.State, issue);
    }

    // An old label, an incomplete scan or a different window cannot prove an effect.
    internal async Task<InputVerification> VerifyAsync(string name, MatchBaseline baseline, bool pinned,
        int timeout, CancellationToken token)
    {
        var clock = Stopwatch.StartNew();
        InputVerification Result(string state, object? match = null) => new(state, clock.ElapsedMilliseconds, match);
        bool Valid() => (pinned || User32.GetForegroundWindow() == baseline.Hwnd) &&
            User32.GetWindowThreadProcessId(baseline.Hwnd, out var pid) != 0 && pid == baseline.Pid;
        if (baseline.Issue != null) return Result(baseline.Issue);
        while (clock.ElapsedMilliseconds < timeout)
        {
            if (!Valid()) return Result("targetChanged");
            Snapshot view;
            try
            {
                view = await Sample(name, baseline.Hwnd, token, Math.Clamp(timeout - (int)clock.ElapsedMilliseconds, 1, 2500));
            }
            catch (TimeoutException) { return Result("timeout"); }
            catch (Exception ex) when (ex is InvalidOperationException || ProviderError(ex))
            { return Result(Valid() ? "unavailable" : "targetChanged"); }
            if (!Valid() || view.Window.Pid != baseline.Pid) return Result("targetChanged");
            if (view.Items.Count > 1) return Result("ambiguous");
            if (view.More) return Result("incomplete");
            if (view.Items.FirstOrDefault()?.State is { Enabled: true } current)
            {
                if (baseline.Previous is { } old && (old.Key.RuntimeId.Length == 0 || old.Key != current.Key))
                    return Result("identityChanged");
                // Reuse the checked control directly in the next decision.
                var row = Describe(view, new(Hwnd: pinned ? $"0x{baseline.Hwnd:X8}" : null)).Rows.Single();
                return Result(baseline.Previous == null ? "appeared" : "enabled", Json(row));
            }
            await Task.Delay(Math.Clamp(timeout - (int)clock.ElapsedMilliseconds, 1, 80), token);
        }
        return Result("timeout");
    }

    internal async Task<InputVerification> WaitDialogAsync(InputContext source, int timeout, CancellationToken token)
    {
        var clock = Stopwatch.StartNew();
        InputContext? candidate = null;
        bool sampledEmpty = false;
        while (clock.ElapsedMilliseconds < timeout)
        {
            var dialog = InputContext.Read();
            bool owned = source.Owns(dialog);
            if (candidate != null && (!candidate.SameWindow(dialog) || !owned))
                return new("targetChanged", clock.ElapsedMilliseconds);
            if (owned)
            {
                candidate ??= dialog;
                try
                {
                    var view = await Bounded(t => Scan(null, 24, t, pinned: dialog.Hwnd), token,
                        Math.Clamp(timeout - (int)clock.ElapsedMilliseconds, 1, 1000), dialog.Hwnd);
                    var active = InputContext.Read();
                    if (!dialog.SameWindow(active) || !source.Owns(active) || view.Window.Pid != source.Pid)
                        return new("targetChanged", clock.ElapsedMilliseconds);
                    var controls = Describe(view, new()).Rows
                        .Where(r => r.State.Key.Role == "Button" && r.Reference != null)
                        .Take(4).Select(r => new { name = Brief(r.State.Name, 48), click = r.Reference }).ToArray();
                    if (controls.Length != 0 || sampledEmpty)
                        return new("dialog", clock.ElapsedMilliseconds, new { hwnd = dialog.Handle, controls });
                    sampledEmpty = true;
                }
                catch (Exception ex) when (ex is InvalidOperationException or TimeoutException || ProviderError(ex))
                {
                    // Native dialogs may have foreground before becoming visible or
                    // finishing layout. Retry only the read, on this same dialog.
                }
            }
            else if (dialog.Hwnd != 0 && !source.SameWindow(dialog))
                return new("targetChanged", clock.ElapsedMilliseconds);
            await Task.Delay(Math.Clamp(timeout - (int)clock.ElapsedMilliseconds, 1, 50), token);
        }
        return new(candidate == null ? "timeout" : "unavailable", clock.ElapsedMilliseconds);
    }

    internal nint? BoundHandle(string? id) =>
        id != null && _targets.Get<Target>(id) is { Pinned: true } target ? target.Window.Handle : null;

    private Item Resolve(string id, CancellationToken token, nint? pinned = null)
    {
        if (!_targets.TryGetValue<Target>(id, out var target) || target == null) throw Stale();
        if (target.Pinned != pinned.HasValue) throw Stale();
        var item = Scan(null, 1, token, target, target.Web, pinned).Items.SingleOrDefault();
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

    public Task<nint> ActAsync(InputAction action, Action dispatch, CancellationToken token, string? guard)
    {
        var pinned = BoundHandle(action.Target);
        return Bounded(t => Act(action, dispatch, t, pinned, guard), token, pinned: pinned);
    }

    [DllImport("user32.dll")]
    private static extern bool IsChild(nint parent, nint child);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern nint SendMessageTimeoutW(nint hwnd, uint message, nint param, string value,
        uint flags, uint timeout, out nint result);

    [DllImport("user32.dll", EntryPoint = "SendMessageTimeoutW")]
    private static extern nint SendMessageTimeout(nint hwnd, uint message, nint param, nint value,
        uint flags, uint timeout, out nint result);

    // Some UIA providers focus the control before performing its action. Restrict
    // native messages to verified children of the explicitly selected window.
    private static bool IsNativeChild(nint owner, nint field, int pid, string kind)
    {
        if (field == 0 || !IsChild(owner, field)) return false;
        User32.GetWindowThreadProcessId(field, out var current);
        if (current != pid) return false;
        var buffer = new StringBuilder(128);
        User32.GetClassName(field, buffer, buffer.Capacity);
        var name = buffer.ToString();
        return name.Equals(kind, StringComparison.OrdinalIgnoreCase) ||
            name.StartsWith($"WindowsForms10.{kind}.", StringComparison.OrdinalIgnoreCase);
    }

    private nint Act(InputAction action, Action dispatch, CancellationToken t, nint? pinned, string? guard)
    {
        var hwnd = pinned ?? User32.GetForegroundWindow();
        var item = Resolve(action.Target!, t, pinned);
        if (action.Type != item.State.Op) throw new InvalidOperationException($"This control requires {item.State.Op}.");
        var element = item.Element;
        var child = (nint)element.Current.NativeWindowHandle;
        bool Native(string kind) => pinned != null && item.State.Key.Role == kind &&
            IsNativeChild(hwnd, child, item.State.Key.Pid, kind);
        Action perform;
        if (action.Type == "type")
        {
            if (element.GetCurrentPattern(ValuePattern.Pattern) is not ValuePattern field || field.Current.IsReadOnly)
                throw new InvalidOperationException("This control is read-only.");
            if (Native("Edit"))
            {
                perform = () =>
                {
                    if (!Native("Edit") || element.Current.IsPassword ||
                        field.Current.IsReadOnly) throw Stale();
                    if (SendMessageTimeoutW(child, WmSetText, 0, action.Text!, AbortIfHungOrExited, 1000, out var result) == 0 || result == 0)
                        throw new InvalidOperationException("Window did not confirm text replacement. Check the field before retrying.");
                };
            }
            else perform = () => field.SetValue(action.Text!);
        }
        else if (element.TryGetCurrentPattern(InvokePattern.Pattern, out var invoke))
        {
            if (Native("Button"))
                perform = () =>
                {
                    if (!Native("Button")) throw Stale();
                    if (SendMessageTimeout(child, BmClick, 0, 0, AbortIfHungOrExited, 1000, out _) == 0)
                        throw new InvalidOperationException("Button did not respond. Check the result before retrying.");
                };
            else perform = ((InvokePattern)invoke).Invoke;
        }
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
            (pinned == null && User32.GetForegroundWindow() != hwnd)) throw Stale();
        if (pinned != null && (guard != null || action.ExpectedHwnd != null) &&
            User32.GetForegroundWindow() != hwnd) throw Stale();
        Desktop.CheckFocus(guard);
        Desktop.CheckFocus(action.ExpectedHwnd);
        t.ThrowIfCancellationRequested();
        dispatch();
        t.ThrowIfCancellationRequested();
        perform();
        return hwnd;
    }

    public static bool ProviderError(Exception error) => error is ElementNotAvailableException
        or ElementNotEnabledException or COMException or NotSupportedException or UnauthorizedAccessException;

    public void Dispose() { _targets.Dispose(); _baselines.Dispose(); }
}
