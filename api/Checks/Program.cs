using Farnaut.Services;
using Farnaut.Models;

static void Check(bool condition, string message)
{
    if (!condition) throw new Exception(message);
}

static string EncodeNote(string text) => Convert.ToBase64String(System.Text.Encoding.UTF8.GetBytes(text));
var log = new AgentTasks();
log.Update("a", "start", EncodeNote("hidden"));
Check(log.Latest == null, "Notes are off by default");
log.ShowNotes(true);
log.AppendNote("!");
log.AppendNote(EncodeNote("a\nb"));
log.AppendNote(EncodeNote(new string('x', 97)));
Check(log.Latest == null, "Invalid notes are ignored");
for (int i = 0; i < 35; i++) log.AppendNote(EncodeNote($"检查 {i}"));
Check(log.ReadNotes(0) is { Length: 32 } entries && entries[0].Text == "检查 3" &&
    log.Latest?.Text == "检查 34" && log.ReadNotes(log.Latest.Id) == null, "Bounded incremental history");
Check(log.Update("b", "start")?.ShowNotes == true, "Opt-in advertised");
log.Update("a", "done");
log.Update("b", "done");
log.AppendNote(EncodeNote("idle"));
Check(log.Latest?.Text == "检查 34", "Keep completed run for local review only");
log.Update("c", "start");
Check(log.Latest == null, "New run starts empty");
log.AppendNote(EncodeNote("ok"));
log.ShowNotes(false);
Check(log.Latest == null && log.Count == 1, "Disabling notes preserves live tasks");

var tasks = new AgentTasks();
Parallel.For(0, 1024, i => tasks.Update((i % 128).ToString("x64"), "start"));
Check(tasks.Count == 128, "Parallel starts are idempotent");
Check(tasks.Update(128.ToString("x64"), "start") == null, "Bound task memory without evicting a live task");
Check(tasks.Update(0.ToString("x64"), "start")?.SessionActive == true, "Retries work at the limit");
Parallel.For(1, 128, i => tasks.Update(i.ToString("x64"), "done"));
Check(tasks.Update(0.ToString("x64"), "status") is { ActiveTasks: 1, SessionActive: true, State: "active" },
    "Parallel completions leave the last task active");
tasks.Clear();
Check(tasks.Update(0.ToString("x64"), "status") is { ActiveTasks: 0, SessionActive: false, State: "idle" },
    "Local reset clears indicators");

var activity = new RecentInput();
Check(activity.Hint(10) == "", "No activity by default");
activity.Touch(0, 100);
Check(activity.Hint(101) == " local=mouse", "Mouse hint");
activity.Touch(1, 900);
Check(activity.Hint(905) == " local=both" && activity.Hint(905) == " local=both", "Shared hint");
Check(activity.Hint(5100) == " local=keys" && activity.Hint(5900) == "", "Separate five-second expiry");
activity.Touch(1, 6000);
activity.Clear();
Check(activity.Hint(6001) == "", "Opt-out clears the hint");

var pacing = new RecordingPacer();
Check(pacing.IntervalMs == 200, "Start at 5 fps");
pacing.ObserveWrite(180);
Check(pacing.IntervalMs == 500, "Backpressure drops to 2 fps");
for (int i = 0; i < 8; i++) pacing.ObserveWrite(1100);
Check(pacing.IntervalMs == 1000, "Keep at least one sample per second");
for (int i = 0; i < 80; i++) pacing.ObserveWrite(10);
Check(pacing.IntervalMs == 125, "Recover, cap at 8 fps");
pacing.ObserveWrite(110);
Check(pacing.IntervalMs == 250, "Back off again after recovery");

DisplayInfo[] screens = [
    new(0, 0, 0, 3840, 2160, true, 2),
    new(1, -1920, -200, 1920, 1200, false, 1.25),
];
var area = new CaptureArea(null, -1920, -200, 1920, 1200);
var region = area.Resolve(screens, true)!.Value.Bounds;
var small = region.Fit(960);
foreach (var scale in new[] { 1d, 1.25, 1.5, 2d })
{
    var display = region with { DpiScale = scale };
    Check(display.Map(small, 123, 321) == (-1673, 443), $"Physical coordinate at {scale}");
    Check(display.Map(display.Fit(null), 0, 0) == (-1920, -200), $"Origin at {scale}");
}
Check(region.Map(small, 0, 0) == (-1919, -199), "Top left of scaled image");
Check(region.Map(small, 959, 599) == (-1, 999), "Bottom right of scaled image");
Check(region.Map(region.Fit(null), 10, 10) == (-1910, -190), "Native coordinates");
Check((area with { Width = 1921 }).Resolve(screens, true) == null, "Reject spanning region");
Check((area with { X = 10, Y = 10, Width = int.MaxValue }).Resolve(screens, true) == null, "Reject overflow");
Check((area with { Monitor = 1 }).Resolve(screens, true) == null, "Reject mixed options");
var tiny = new CaptureArea(null, 0, 0, 3, 5).Resolve(screens, true)!.Value.Bounds;
Check(tiny.Fit(640, true) == new System.Drawing.Size(2, 4), "H.264 needs even dimensions");
try
{
    region.Map(small, 960, 0);
    throw new Exception("Point was not rejected");
}
catch (ArgumentException) { }
Console.WriteLine("Task status, input hints, recording pacing and desktop geometry checks passed.");
