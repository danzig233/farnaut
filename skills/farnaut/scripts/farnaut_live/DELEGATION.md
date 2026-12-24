# Delegate to Live (Beta)

Read this only when delegating a task. Start the Farnaut task first. Keep it active until the result and any cleanup are verified.

### Controller setup

Install the optional dependencies in the same environment as the CLI. For an existing pipx install, use `pipx inject farnaut 'playwright>=1.50,<2' 'keyring>=25,<26'`. From a source checkout a fresh installation can use `pipx install './skills/farnaut[live]'`. Chrome, Edge or a Playwright Chromium installation is required.

Have the user run `farnaut live setup` privately in the controller's interactive terminal. This stores the key in the OS vault. An inherited `OPENAI_API_KEY` takes precedence and setup will leave it unchanged. WSL uses Linux Secret Service separately from Windows Credential Manager. If the vault is unavailable, the user can supply the environment variable privately before launching the controller. Never ask for the key in chat or pass it to the remote host.

### Scope and execution

**The calling agent sets scope. Live chooses and executes the steps.** Before dispatch, inspect only what is needed to bind permissions and confirm the view. Use `info`, `windows` and a local screenshot as needed. Leave the desktop at the actual starting state. Do not pre-open apps, position windows, operate controls, split work into observation prompts, run a timer loop, transcribe Live's replies or perform a routine final write yourself.

Use one `live do` with the user’s goal, constraints, destination, stopping condition and expected evidence (up to 300 characters). Include task preparation and completion in the goal. Supply enough tools to act, even if the goal mentions watching. A view alone permits observation. For an unavailable permission, report the gap instead of quietly changing who drives.

```bash
farnaut live do "Open a new editor. In a blank document enter Orbit test, verify it visually and leave the document open without saving." --region 100 100 1200 800 --allow windows arrange keyboard --app notepad --shell open_editor 'Start-Process notepad.exe'
```

A single `do` with `--region X Y W H` or `--monitor N` opens a dedicated feed, keeps it during help and closes it on completion. The crop is fixed in physical pixels. Cover all required windows and dialogs. Only share an authorized view, including any occluders. OpenAI receives that view, the goal, granted tool names, results and replies. Billing applies. The controller needs a browser and private `farnaut live setup`.

| Grant | What Live can decide |
| --- | --- |
| `--allow pointer keyboard --hwnd HANDLE` | Use either or both in the confirmed foreground window. Keyboard input affects focus even outside the crop. |
| Add `paste` with `keyboard` | Allow temporary clipboard use for non-ASCII text when direct typing is unreliable. The host tries to restore plain text. Formatting can be lost. Avoid sensitive clipboards. |
| Add `windows` to `--allow` | Locate and focus authorized windows. Repeat `--hwnd` for existing ones. Add `arrange` only for moving or resizing them within the view. Add `layout` for structural hints. Titles and selected labels may leave the crop. |
| `--app PROCESS` with `windows` | Bind newly visible windows of the process. This includes other new windows of that process. Existing windows need their own handle, including apps reusing a tab. |
| `--shell NAME SCRIPT` | Choose when to run an approved fixed command, including an app launch or independent file verification. Name each command for its effect. Keep verification separate from the write. An app grant alone cannot launch it. |
| `--shell-input NAME SCRIPT` | Supply one line of data on stdin to an approved fixed command. Validate it as data. Never interpret it as code. |
| `--handoff` | Request a specific desktop action from you if blocked. Omit unless authorized. |

Use only necessary grants. Shell names are single-use, up to four per goal, five seconds each, first 600 stdout characters shared. Never embed credentials. Keep sensitive fields, command prompts and unrelated windows out of input scope. For registered native buttons use `live start --action HWND BUTTON MARKER` before `do`.

**Timing belongs to Live.** Provide the duration and the event it starts from. Say whether work must happen during the interval or only afterward. Live starts the activity, verifies motion and selects interactive or end-of-interval review. The SDK sends Live its own capability guidance and state. Leave tool selection to Live. Allow time for setup and saving with `--budget 120` (normally 60, maximum 180 active seconds). `follow` uses wall time (1–120 seconds, one interval per goal). It cannot verify playback or guarantee an exact stop. Only use `--when` if an external event must occur *before any action*, never when Live needs to cause that event. It waits up to 15 seconds with tools disabled.

Use **`--act-for 60` only to cap the whole action phase** when the target is ready. The first dispatched input, window change or command starts a monotonic clock. It runs through help and reconnects. The SDK stops starting new actions at the deadline. Already dispatched work can finish later. The cap does not guarantee continuous activity. Do not combine with `--handoff`. If a task needs actions after watching, such as saving or closing, describe the observation interval in the goal and leave time for cleanup. Without an explicit budget, a cap adds up to 30 seconds for overhead, with a minimum total budget of 60 and maximum of 180. A short overall budget may end work early.

Ask for direct evidence when reading small labels, numbers or names. Live can request a native detail crop. Its short replay can help identify a missed event, with no guarantee every moment was sampled. Keep uncertain readings explicit.

For a pre-existing explicit **Live** feed (created with `live start`, separate from local `watch`), omit both view flags. Optional `live start --region X Y W H --instant` pre-negotiates with OpenAI before `do` without sending the screen. `--keep-alive 15` allows billed context reuse for related goals with identical scope. Do not use repeated goals to simulate continuous observation. Explicit feeds require `live stop`.

**Answer the next request.** Both `do` and `reply` wait for help or a final result. If `state` is `needs_help`, read `request.kind` and `request.question`. Check authorization and `replyWithinSeconds`. Reply directly for an immediate answer. For longer work, acknowledge the ID promptly with `farnaut live progress REQUEST_ID thinking` or `farnaut live progress REQUEST_ID executing`. Move from thinking to executing when useful. Live receives only changes in request ID, state and desktop ownership, then your final answer. Never send private reasoning or repeated heartbeats. Check that progress succeeded before starting an action. Keep time for verification and reconnection.

| Kind | Your role |
| --- | --- |
| `advice` | Resolve the specific reasoning question. Return a concise conclusion and evidence. |
| `work` | Do the requested independent lookup or computation. Avoid changing state. Live can continue observing and acting independently. Keep the desktop and shared files unchanged. |
| `desktop` | Live can observe while you control input. Confirm `desktopOwner` is `agent`. Recheck the target, perform only the requested authorized step, and verify it. Return the actual outcome and any uncertainty. |

One request can be outstanding. Only `desktop` transfers input control. Release it by replying after verification. Live can finish an independent step before acting on the reply. Do not resubmit the same work.

The SDK can open up to three additional billed connections on explicit provider expiry with recoverable progress. It carries forward receipts, a fresh view and any timed review samples. It cannot restore every frame or the model's full state. The original deadlines remain in force. Never manually restart an uncertain action.

Use `farnaut live status` to recover a pending question. If `transport` is `waiting_for_reply`, the provider connection expired. Keep working on the same request. Replying will reconnect with the goal, evidence and a fresh view. Never restart a goal to answer an existing request.

Reply once using the returned ID. Keep it under 600 characters. Decline requests outside scope or beyond the time budget. Never execute model-supplied text as code. Live receives a new picture and decides what comes next. Repeat only on a new request.

```bash
farnaut live reply REQUEST_ID "The source confirms two columns."
farnaut live reply REQUEST_ID --decline "Changing this setting is outside the goal."
```

For an integrated host, `live.do(goal, on_request=handle)` acknowledges each question as thinking and waits for the next one automatically. The callback receives the request, checks scope and returns a short answer or `None` to decline. Use `live.progress(request["id"], "executing")` when starting execution.

**Report from evidence.** Live verifies its own work. Report missing effects and who actually performed each part. Never silently finish a step and count it as Live success. `finished` ends the conversation. Check `reply`, `input`, `windows`, `shell` attempt statuses and `batches[].results[]`. Completed input confirms dispatch only. A UI marker confirms a visible change. Look for evidence of persistent effects at the destination. On interruption, timeout, `unknown` or `dispatched_unverified`, stop Live and reconcile actual effects before resuming. Never replay the whole goal blindly. For slow goals compare `timingMs.goalSent` with `timingMs.total` and the first tool timestamp in `segments`. Close any explicitly started feed with `farnaut live stop`. If `cleanupPending` is reported, check `live status` before starting a new goal.
