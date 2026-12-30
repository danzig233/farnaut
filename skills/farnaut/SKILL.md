---
name: farnaut
description: Control a paired Windows PC with Farnaut. Use shell, files, desktop input, screenshots and local observation directly. Delegate to Live only for continuous visual decisions or by request.
license: MIT
---

# Farnaut

## Start here

Use Farnaut directly by default. Stay in the current conversation for shell work, files, navigation, editing, occasional checks and user steering. Use local `watch` to wait for visual changes or review recent frames.

Use **Live (optional Beta)** when explicitly requested, or when repeated changes drive the next action and sharing the view and paid model use are authorized. Read [Delegate to Live](scripts/farnaut_live/DELEGATION.md) before touching the desktop. Delegate the entire authorized goal once from the actual starting state. Live owns setup, actions and verification. Assist only on request.

Keep one `FARNAUT_SESSION`. Run `farnaut task start` before working. Keep it active through waits and requests for help. Release feeds you started, run `farnaut task done` and check `sessionActive: false`.

Check `checkedInput` once in the task response. If false or missing, omit `--verify`, `--dialog` and input `--region`. Use a separate observation, window check or screenshot. Update both the tray app and CLI to 0.8.1 or later for combined checks.

## Working directly

1. Identify the target and one observable sign of success. For UI work, check the active `hwnd` with `farnaut observe`, or locate another window with `farnaut windows`.
2. **Batch predictable steps within a confirmed target.** Recheck the target after a tab, pane, menu or dialog opens. Check focus before typing or pressing Enter.
3. Use one check per decision. Reuse verified observations. Verify important effects at the destination.

If task start returns `showNotes: true`, attach a short public action summary in the user's language to the first ordinary command of each meaningful step, e.g. `farnaut --note "核对窗口位置" windows`. One per batch is enough. Never include commands, typed values, private reasoning, secrets or text copied from the desktop.

**Screenshot default** — use a small JPEG for orientation, then crop around the expected change. Reserve a full-resolution window for cases where the entire view needs fine detail.

```bash
farnaut screenshot overview.jpg --region 100 200 1280 720 --max-side 768 --quality 60
farnaut screenshot detail.png --region 160 240 480 160
```

Replace example regions with live physical bounds. For a nested crop, scale thumbnail offsets by `desktopWidth/width` and `desktopHeight/height`, then add the original region origin. Reuse crop bounds while the layout holds.

## Direct desktop control

| Goal | Start with | Act and check |
| --- | --- | --- |
| Commands, files or persistent state | `shell`, `ls`, `put`, `get` | Query the resulting file or application state. |
| Inactive window or changing focus | `observe --hwnd HANDLE` | Use references from that window alone. Optional `--verify NAME`. Omit input flags `--hwnd`, `--dialog`, `--out`. |
| Already active controls | `observe` or `observe --web` | Guard with `--hwnd`. Choose `--verify NAME` for a control change, `--dialog` for an expected popup or `--region` with `--out` for visible results. |
| Shortcuts or ignored pointer messages | Confirm focus | Use `keys` or plain `type` with `--hwnd`. |
| Custom drawing or precise positioning | Regional screenshot or `observe --visual` | Use image pixels with `--from FRAME --hwnd HANDLE`. |

**Reference origin matters.** Only text and `--web` observations accept `--hwnd`. Their references stay bound even if the window becomes active. Some apps bring themselves forward. Verify background actions on the same handle.

```bash
farnaut observe --hwnd 0x00120304
farnaut batch "type @51 'New title'" "click @52"
farnaut observe --hwnd 0x00120304 --find 'Updated'
```

**Switch windows** by handle with `farnaut focus 0x00120304` when requested, to restore a minimized window or when foreground input is needed. Check `isActive` in `windows` and refresh the target observation before continuing. If focus fails or moves away, inspect the original window with `observe --hwnd` before retrying. Use fresh references after switching modes. Check for a separate dialog in `windows` if the owner stops accepting input.

## Batch predictable actions

Substitute live handles, references and coordinates. Match the reference to its returned operation. A `type` reference takes the entire replacement value directly. A `click` reference may invoke, select, toggle, expand or collapse. Check `checked`, `selected` or `expansion` first. Missing state means unknown.

Quote each step. Put shared flags last. If Apply starts disabled, request its transition in the same call. Use the actual `verification.match.click` from the receipt in place of `@44` below.

```bash
farnaut batch "type @41 'North'" "type @42 'West'" "click @43" --hwnd 0x00120304 --verify 'Apply' --timeout 2
farnaut click @44 --hwnd 0x00120304 --verify 'Changes applied'
farnaut batch "keys ctrl+a" "type 'New title'" --hwnd 0x00120304
```

**Expected popup** — Use `farnaut click @45 --hwnd 0x00120304 --dialog --timeout 2` when authorized to inspect it. On success, `verification.match` gives the new `hwnd` and up to four named button references. Check the dialog and authorization before acting. Guard the next click with the new handle. Only direct, same-process owned windows qualify. If ownership is unclear or the list is insufficient, inspect `windows` and the intended target.

**Within one window**, `--hwnd` cannot distinguish an editor from a chat box or terminal. Look for the intended control's `focused` state or a caret in a fresh crop. If unclear, explicitly focus the intended area and check again. A delay alone cannot confirm focus. Where Enter could send or execute text, verify the destination and authorization first.

Plain `type` inserts Unicode at the caret or replaces selected text. Some editors drop embedded newlines. In a confirmed multiline editor where Enter inserts a line break, batch separate `type` steps with `keys enter` between lines. Verify line breaks before continuing. `--clipboard` can lose formatting. Send multi-part shortcuts as consecutive `keys` steps in one batch.

## Choose the smallest useful feedback

- Default to status alone. Apply session deltas (`added`, `changed[].after`, `removed`) to the previous view. Empty deltas apply only within scope. Reserve `--full` for a lost baseline. Filters and limits still apply. With `more: true`, narrow `--find` or raise `--limit` up to 40.
- Use names, roles, groups and `--layout` for navigation. Labels can repeat, truncate or shift. Refresh stale references after changes or two minutes. If `--web` is empty, retry without it.
- **An edit control's accessible name can stay blank after successful input.** Verify visible text with a fresh crop. For sensitive fields use a non-sensitive application response. Avoid retyping on uncertain evidence.
- For exact text, names and amounts, check native pixels with a fresh regional PNG. Use regional OCR as supporting evidence. Attach a crop to the input itself with `farnaut type @51 "New title" --hwnd 0x00120304 --region 100 200 400 80 --out check.png`. Use physical desktop coordinates. PNG keeps native pixels. Without `--region`, `--out` captures a whole monitor as JPEG.

```bash
farnaut observe --ocr --region 100 200 640 360
farnaut observe --visual --region 100 200 640 360
farnaut screenshot view.jpg --region 100 200 640 360 --quality 65
farnaut click 118 73 --from ab12cd34ef56 --hwnd 0x00120304
farnaut scroll -2 118 73 --from ab12cd34ef56 --hwnd 0x00120304
farnaut drag 42 60 260 60 --duration 450 --from ab12cd34ef56 --hwnd 0x00120304
```

Keep regions within one monitor. Negative origins are valid. For pointer actions use saved pixels and their own `frame` directly. Farnaut handles DPI. Refresh after scrolling, layout changes or two minutes. Layout and OCR positions are unsuitable for precise clicks.

Pointer messages leave the system cursor in place. Scroll over the intended pane (negative for down). Check that content moved before assuming the end.

**Drag** between two visible points in the same window's client area. Capture both endpoints in one fresh frame, then check the destination or changed state. Apps polling physical button state may ignore drag messages. Use a control or shortcut if the target stays put. Screenshots include covering windows. To position a window use `farnaut arrange 0x00120304 left --region 100 100 1200 800`. Use `left`, `right` or `fill` with a visible physical region. Check actual bounds and focus. Window size limits can prevent a match. For cross-window transfers use application commands or file operations. Refresh frames after moving, resizing or restoring windows.

## Verify and recover

- `--verify NAME` checks one distinctive name substring in the same window before and after input. `verified: true` means a unique enabled match appeared or the same disabled control became enabled. An old enabled label, ambiguous match or incomplete scan leaves the effect unconfirmed. Use a crop for unreliable values. For an existing state, `farnaut wait --control 'Ready' --timeout 5` checks the current foreground.
- `--timeout` for `--verify` or `--dialog` controls the post-input wait (0.1–15 seconds, default 5). If `verified: false`, inspect `verification.state` and any saved crop. After a timeout check for a delayed result before considering another input.
- `windowChange` reports changes in foreground, focus or availability. Check `relation`, `hwnd` and `targetEnabled`. Separate focus-changing steps like Tab from plain typing. A batch can stop before sending keys to a different native control. Several fields may share a native handle, so confirm the destination visually when uncertain.
- Use `--gone` for a previously observed match. `farnaut wait --stable` indicates brief structural stability. Even `--wait-close` can follow cancellation. Confirm persistent effects at the source.
- For direct input check exit status, `ok` and `outcome`. On `notExecuted`, correct the precondition. Input success confirms dispatch. With `executed`, `unknown`, timeouts or disconnects, inspect effects before retrying or switching methods. Verification or capture can fail after success.
- For interrupted batches inspect `executedCount` and zero-based `failedAtIndex`. Resume only outstanding steps. Avoid repeating uncertain submissions or toggles.

## Context and sessions

Check `farnaut task status` after interruption. `ctx` and `context` provide hints. Missing hints can mean unchanged or unavailable. Local activity is advisory. Respect explicit pauses. Desktop input requires an unlocked Windows session.

## PowerShell and files

Quote scripts locally. Single commands use fresh processes. Named sessions require **Enable interactive terminal**, reject piped input and expire after ten idle minutes.

```bash
farnaut shell 'Get-Date'
farnaut shell --session work '$here = Get-Location'
farnaut shell --session work 'Write-Output $here'
farnaut shell --session work 'exit'
farnaut put local.txt reports/note.txt
farnaut get reports/note.txt copy.txt
```

Use `--timeout` for 1–120 seconds. Exit 124 ends a named session. After a timeout, check the target file and application state before retrying. Resume only the missing operation. Narrow truncated output. Remote paths use the configured root (`--root 1` selects the second). Choose fresh local paths for downloads and screenshots.

## Motion and video

Use `farnaut record 5 --region 100 200 640 360 --quality 55 --out demo.mp4` for a silent clip. Recording supports 1–300 seconds, adapts from 1 to 8 FPS and skips unchanged frames. Set `--fps` for fixed sampling. Add `--keyframes steps` for timestamped changes. Brief events may be missed. Stop live previews when done.

## Watch a changing region locally

Keep driving the desktop yourself. Use `watch` when a visible change has no reliable control, when checking several steps in the same pane, or when a brief event might vanish between calls. It needs no model, browser or OpenAI key. For one check use a screenshot.

```bash
farnaut watch start --region 100 200 640 360
farnaut watch frame before.jpg
# Perform the authorized action, then use the cursor from before.jpg's response.
farnaut watch frame after.jpg --since CURSOR --wait-change 5
farnaut watch detail label.png 118 73
farnaut watch replay recent
farnaut watch stop
```

- Use only the checks needed. Without `--since`, waiting starts now. A cursor includes changes since a previous frame in the same feed, even if the view changed back. On `changed: false` no file is created. Cursor motion can change pixels. Confirm the intended effect before acting again.
- For **small text, numbers and names**, pass a point in the current watch image to `detail`. It takes a fresh native crop up to 224×224 inside the watched area. Read the crop or report uncertainty. Only this fresh crop and regular screenshots supply a frame ID for `--from`. Use the crop's own coordinates.
- `replay` saves up to three historical samples from the last six seconds in a new folder. Ages are relative to the request. Use a fresh view for further actions. Use `record` when you need a longer timeline.
- The feed adapts by default. Use `--fps 2` to limit traffic. The region stays fixed for up to 300 seconds. Restart after moving the target. Stop when done.

## First connection

Skip setup if `farnaut info` already works. Use the [latest release](https://github.com/danzig233/farnaut/releases/latest).

1. On Windows, unpack the matching x64 or ARM64 ZIP and launch `Farnaut.exe`. For another machine use a reachable private IP on a trusted network. Loopback only works locally. Restrict access to the controller. Administrator access requires local UAC confirmation.
2. On macOS or Linux, install the downloaded wheel with pipx and Python 3.10+, or run `pipx install ./skills/farnaut` in a source checkout. Direct control and local observation need no OpenAI key. Install the optional `live` extra only for delegation.
3. Have the user use **Copy connection code** in the Windows tray and paste it privately into `farnaut connect`. Never request the code in chat or expose credentials. Confirm with `farnaut info`.
