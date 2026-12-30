# Farnaut Live（Beta）

Live 是 Python SDK 的一种使用方式。现有 Windows 0.7.2 托盘程序即可提供通用视频、观察和输入接口。透明浮窗需要 Windows 端 0.8.0 或更高版本。

## 选择模式

| 下一步需要的信息 | 推荐操作 |
| --- | --- |
| 静态内容、已知命令、明确的编辑目标，或需要用户边做边补充要求 | 主 Agent 直接使用 Farnaut，按需读控件、截图和 Shell 结果 |
| 只想知道画面有没有变 | 主 Agent 用本地采集等待变化，再检查新帧 |
| 需要连续辨认画面并决定下一步，或等待不易用控件检测的视觉条件 | 一次 `live do` 覆盖整段判断和操作。等待特定条件时可加 `--when` |

用户指定 Live 时，把完整任务交给 Live 一次。Live 自己决定如何启动应用、开始操作、观察、写入、保存、验收和收尾。主 Agent 划定授权范围、提供可调用的工具，在 Live 提出具体求助时协助，并如实转述证据。仅当用户明确限定某一段时才缩小委派范围。

## 本地观察

安装随 Skill 分发的控制端并完成 `farnaut connect`。以下命令共用一条连接，不访问模型。

```bash
farnaut watch start --region 100 200 800 450
farnaut watch frame first.jpg
# 执行操作后，将 CURSOR 换成上一步返回的 cursor
farnaut watch frame changed.jpg --since CURSOR --wait-change 10
farnaut watch detail label.png 120 75
farnaut watch replay recent
farnaut watch stop
```

- 首选能覆盖目标的最小区域。四个数是桌面物理像素坐标 X、Y、宽、高，须在同一显示器内。Windows 在传输前裁剪。区域不会跟随窗口，移入的内容也能被拍到。使用 `--monitor 0` 可选整屏。
- 默认自适应采样，静止时约每秒一帧，画面持续变化时最高 8 FPS。慢链路可以指定 `--fps 2` 固定采样。默认 JPEG 质量 65，最长边 960，可用 `--quality` 和 `--max-side` 调整。
- `frame` 使用新文件名。默认从本次请求开始等待，带上同一次采集的 `--since` 可包含发起等待前已发生的变化。JPEG 变化即返回，光标变化也算。超时返回 `changed: false`，不创建文件。判断业务状态仍需检查画面或应用数据。`detail` 使用当前采集图中的像素，重新抓取最多 224×224 原像素并返回可用于 `--from` 的帧编号。`replay` 将最多三张历史样本按先后顺序存入新目录。需要完整时间线时用 `farnaut record` 录制。
- `watch` 只在本机采集，无法转为模型任务。最近六秒最多缓存 36 张 JPEG，共 4 MiB。每个 `FARNAUT_SESSION` 独立，默认 300 秒到期，`--seconds` 可缩短。窗口布局变化、断流或托盘停止视频时重新检查范围再启动。

日常分屏可直接使用 `farnaut arrange HWND left --region X Y W H`，另一窗口用 `right`。检查实际返回的 `rect` 和焦点。控制端通过已配对的 Shell 执行窗口定位，应用的最小尺寸可能限制结果。

## 由 Live 主导任务

### 在主 Agent 一端启用 Live

普通命令与本地 `watch` 均无需额外配置。Live 需要 Chrome、Edge 或 Playwright Chromium。已经通过 pipx 安装 Farnaut 的用户，在控制端执行下列命令。源码首次安装也可用 `pipx install './skills/farnaut[live]'` 代替第一行。

```bash
pipx inject farnaut 'playwright>=1.50,<2' 'keyring>=25,<26'
farnaut live setup
```

在隐藏提示中输入自己的 OpenAI API Key。SDK 使用 Windows 凭据管理器、macOS 钥匙串或 Linux Secret Service，服务名为 `Farnaut.Live`。已设置 `OPENAI_API_KEY` 时优先使用该环境变量，`setup` 不会改写凭据库。请勿把密钥发进聊天、写入 Skill 或交给 Windows 被控程序。

WSL 和 Windows Python 使用各自的凭据库。若 WSL 没有可用的 Secret Service，可在自己的 Bash 终端中临时输入密钥，再从同一终端启动主 Agent。已经运行的 Agent 无法读取后来设置的变量。使用完毕后在该终端执行 `unset OPENAI_API_KEY`。

```bash
read -rsp 'OpenAI API key: ' OPENAI_API_KEY && export OPENAI_API_KEY
printf '\n'
```

### 交付目标

优先使用一条带共享范围的指令。以下示例假定允许在该区域操作新打开的编辑器。

```bash
farnaut live do "打开一个新的记事本窗口，在空白文档中写入演示标题「轨道观察」，核对画面中的标题，保留窗口，不保存。" --region 100 100 1200 800 --allow windows arrange keyboard --app notepad --shell open_editor 'Start-Process notepad.exe'
```

指定 `--region` 或 `--monitor` 会为该任务新建采集，结束或中断后自动停止，求助期间保留。若同名会话已有采集，先检查范围，复用时省略两个选项。应用授权仅允许绑定对应新窗口。启动需要另行提供具名命令。若程序复用已有窗口，必须有相应的句柄授权。授权 `arrange` 后，Live 可调用 `arrange`，选择 `left`、`right` 或 `fill` 调整已绑定窗口，SDK 根据共享范围用固定脚本定位，再返回实际边界供核对。

**限时操作**适用于目标已经就绪、所有输入都要在同一时段内完成的任务。用 `--act-for 60` 从第一项输入、命令或窗口变更的下发开始计时。默认总预算会扩大到至少 60 秒或动作时限加 30 秒，最多 180 秒。手动指定的 `--budget` 优先，至少要覆盖动作时限。准备、重连和最后的核验也消耗总预算。余量不足时操作可能提前结束。限时任务逐步检查时钟，不能同时开启 `--handoff`。到期后不再下发新动作。已经交给 Windows 的命令可能继续执行。

**限时观察**适用于看完后仍要保存、关窗等任务。持续任务用自然语言说明时长与起点。Live 负责先启动活动、确认状态，再选择 `follow` 的时长和检查间隔。需要边看边做时，Live 选择 `act`，启动时立即取一帧，之后每次收到新画面都可以操作。只需看完再判断时，Live 选择 `review`，SDK 最多附上八张带时间的快照，最后请求一次判断。长任务会自动拉大采样间隔，短暂事件可能漏掉。每个目标允许一次计时，持续 1 至 120 秒，间隔 1 至 15 秒。时间按墙钟计算，推理可能跨过采样点，应用暂停或缓冲不会暂停计时。时间到达后还要复核实际进度。

`do` 会创建计费的 WebRTC 会话。服务端明确报告到期且已有可核对进展时，SDK 最多续接三次，可能产生额外费用。连接时发送所选画面、快照、目标、已授权的工具名称、工具结果和主 Agent 的回复。麦克风关闭。每个目标默认有 60 秒活动时间，可用 `--budget` 设置 1 到 180 秒，需覆盖准备、观察和收尾，主 Agent 确认接手后暂停该计时，保持连接仍可能计费。整个任务受本地采集剩余时长限制。单独启动的本地观察继续到停止或到期。未指定区域或显示器的 `live start` 仅允许本地观察。

### 连续操作

已决定使用 Live 时，需要提前检查采集区域时可以启动 `farnaut live start --region 100 200 800 450 --instant`。Python 对应 `live.start(region=[100,200,800,450], instant=True)`。这会向 OpenAI 申请一次连接票据。检查共享范围和焦点后即可提交任务，无需轮询。若立即提交，仍会等预热完成。单纯观察用默认的本地采集。

`farnaut live status` 的 `instant` 显示准备中（`preparing`）、可用（`ready`）、已使用（`consumed`）、过期（`expired`）或回退（`fallback`）。准备失败或票据已过期时，后续 `do` 使用常规连接。已经激活后不会因连接错误重放操作。浏览器在本次采集期间常驻，`live stop` 会释放资源。默认不保留计费会话。

任务内模型可用 `watch` 等明确的视觉条件，每个目标最多两次，每次观察至多 8 秒。短暂加载用 `observe`。识别小字可用 `detail` 获取共享区域内最多 224×224 个物理像素的局部图，每个目标最多四次。所有键鼠定位仍使用总览。以上工具都由模型选择，无需主 Agent 另发指令。

使用 `--keep-alive` 时，SDK 在本地提前准备 WebRTC offer，可以同时检查共享区域。无需刻意等待。首次 `do` 仍需完成远程建连。`timingMs.offerPrewarmed` 表示用了预热对象，`sessionReused` 表示直接复用了已建立的模型会话。`segments[].waits` 记录每次附图前的等待毫秒数和是否检测到明显变化。画面变化不保证操作成功。

同一目标里的多步操作只用一次 `do`。`segments[].follow` 记录模式、计时起点、实际间隔和各帧相对于计时起点的毫秒数。本地浏览器在采集结束时退出。可为一组相关目标打开 `--keep-alive 15`，在本地预热浏览器，并在成功结束一次操作后最多保留 15 秒的模型连接和上下文。支持 1 到 30 秒，默认 0。空闲时画面轨输出黑帧，工具令牌作废，连接仍可能计费。下一次任务重新检查能力、脚本、窗口和进程，范围一致才可复用。不同任务需要隔离上下文时关闭保留或结束采集。

```bash
farnaut live start --region 100 200 800 450 --instant --keep-alive 15
farnaut live frame preview.jpg
farnaut live do "沿时间轴滚动检查更新中的图表。出现异常标记时打开详情，读出时间和指标后停止。最多滚动三次。" --allow pointer --hwnd 0x00120304
farnaut live stop
```

- 等待特定画面时，使用 `farnaut live do "读出完成数量" --when "进度条显示完成"`。先由 GPT-Live 观察，若未及时触发，则根据画面变化或首次等待约三秒的结果附图确认，至多三次。观察阶段禁用工具。15 秒内未确认就退出。此模式单独建连，触发后再结合当前图像判断是否行动。
- `--allow keyboard paste` 允许非 ASCII 文本借助 Windows 剪贴板输入。仅适用于可临时覆盖剪贴板的场合。客户端尝试还原纯文本，富文本格式可能丢失。输入后核对画面。
- `--allow windows pointer keyboard --hwnd 0x00120304 --hwnd 0x00200305` 允许列出指定窗口并切换焦点。可加 `layout` 读取前台控件名称和状态。窗口标题、程序名及选定布局会发送给模型，注意截图区域外的信息。输入前核对共享区域覆盖目标。
- 打开应用时，配合固定命令和 `--app` 授权任务中新出现的指定进程窗口，例如 `--allow windows pointer --app msedge --shell open_preview 'Start-Process msedge -ArgumentList "--new-window","about:blank"'`。授权包含该进程在任务期间新出现的其他窗口。已有窗口请用句柄。Python 使用 `hwnd=[handle1,handle2]` 或 `apps=["msedge"]`。
- `--shell-input upper '[Console]::ReadLine().ToUpperInvariant()'` 允许模型通过标准输入提供一行最多 512 个可打印字符。Python 使用 `shell_input={"upper":"[Console]::ReadLine().ToUpperInvariant()"}`。与 `--shell` 共享四条命令的上限。输入属于不可信数据，脚本不得将其作为代码执行。

### 读懂延迟

- `timingMs.preflight` 从后台预热开始累计，单位为毫秒。`ticket` 包含浏览器启动、本地协商和申请票据。若准备和任务重叠，这段耗时不能和任务耗时直接相加。
- `workerReady`、`offerReady`、`answerReady`、`ready`、`goalSent` 和 `total` 从提交任务开始累计。`workerReady` 包含等待预热完成的时间。`instantUsed` 表示本次使用了预连接票据。`goalSent` 只表示目标已发出。
- `segments[].close` 可记录是否收到服务端关闭确认、原因和最近一次报告的用量秒数。`backendTokens` 单独汇总当前目标操作期间收到的 Responses 用量，不覆盖所有触发、复用或异常断线情形。两者都不能直接用作账单。
- `segments` 按建连分段，各段的请求、响应、工具和快照时间从该段目标发送时算起。`agentWait` 可能与操作重叠。`video` 记录浏览器最近一次采样的出站视频尺寸、累计帧数和字节数，无法据此推断模型实际看了多少帧。
- `visualTrigger` 区分任务前的原生委派、快照确认和超时。`visualWatch` 记录收到的原生委派次数、主动快照检查次数和视频发送统计。任务内的 `segments[].watches` 记录唤醒来源和等待时长。来源为 `change` 时仅代表本地画面变化，仍需看图确认。

### 分工和回传

Live 根据目标、当前画面和可用工具决定下一步。主 Agent 保持共享区域、焦点和剪贴板稳定，按求助介入。每个目标只发送一次 `do`。

- 对画面中的目标，优先让 Live 直接操作。先用 `farnaut windows` 确认前台窗口和共享区域，再用 `farnaut live do "滚动到合计行，读出可见金额" --allow pointer --hwnd 0x00120304`。按需改为 `--allow keyboard` 或 `--allow pointer keyboard`。Python 对应 `live.do(goal, allow=["pointer", "keyboard"], hwnd=handle)`。每次 do 单独授权。键盘作用于焦点控件，快捷键可能影响截图外的状态。避免在终端、涉及敏感信息或焦点不清的窗口授权。
- Live 自选单击、双击、右击、移动、滚动、拖动、常见组合键和单行文本。每组上限 6 步，每个目标上限 96 组。操作后自动附新图，核对视觉结果。若目标切换或结果未知，先检查实际状态。
- 一步能解决的查询可以随目标注册。比如 `farnaut live do "核对预览里的日期是否为今天" --shell today 'Get-Date -Format yyyy-MM-dd'`。每个目标最多提供 4 条已授权的固定 PowerShell 命令，每条限一行、512 字符、5 秒、一次尝试。模型按名称调用，不能改写命令。成功时最多回传标准输出的前 600 个字符。请自行限定输出并确认可以分享，尤其注意命令可能产生的副作用。
- Live 需要协助时，`do` 或 `reply` 返回 `state=needs_help`、`request.id`、`request.kind`、`request.question` 和剩余秒数 `replyWithinSeconds`。`advice` 用于推理，`work` 用于独立的只读查询或计算。两类请求提交后立即返回编号，Live 可在后续轮次继续观察或执行已授权的独立操作。一次只保留一个待答请求，无独立步骤时自动等待回复。
- 任务已获授权且需要主 Agent 协助操作桌面时，在 `do` 上加 `--handoff`。只有这时 Live 才能提出 `desktop` 请求。此时 `desktopOwner=agent`，Live 保留观察能力，命令与点击暂停。主 Agent 核对权限后执行并检查效果，回复后交还控制权。来自模型的请求不会自动执行。
- 能立即回答时直接回复。耗时较长时先运行 `farnaut live progress REQUEST_ID thinking` 或 `farnaut live progress REQUEST_ID executing`。后者也可用于从分析转入执行。请求编号、类型、阶段、桌面控制权同步到 Live 上下文，只在状态变化时更新，无须发送思考内容或定期续期。`live status` 的 `agentState` 从 `waiting` 进入对应阶段。主 Agent 应在执行前核对请求仍然有效，预留核验和重连时间。
- 主 Agent 按实际情况选择 `farnaut live reply REQUEST_ID "结果和证据"` 或 `farnaut live reply REQUEST_ID --decline "原因"`。每条回复上限 600 字符。连接有效时回复立即加入上下文。Live 完成当前步骤后根据回执与新画面继续判断。若服务端在等待时报告到期，`transport=waiting_for_reply` 表示本地仍保留问题，按原编号回复即可。控制端会带上目标、求助记录、工具结果和新画面重新建连，`resumes` 记录续接次数。若模型在已回复但尚未验收时到期，同样可以续接。同一条求助不会反复触发续接。每个目标最多 6 次求助，续接次数与无求助的续接共享上限。若执行结果不确定、主动停止、画面失效或采集超时，不自动续接。
- `state=finished` 表示会话结束。查看 `reply`、`input`、`windows`、`shell` 和 `batches` 并核实目标状态。`interrupted` 表示中断，请先检查已经发生的操作。过期或重复的回复会被拒绝。

### 原生控件

默认只读。若需点击，在启动时重复使用 `--action HWND BUTTON MARKER`。用 `farnaut windows` 和 `farnaut observe --hwnd HANDLE` 核对目标。画面范围和点击授权独立。以下为测试窗口示例，替换其中的句柄、控件名和区域。

```bash
farnaut live start --region 100 200 800 450 \
  --action 0x00012345 DemoSave DemoSaved \
  --action 0x00012345 DemoReview DemoReviewed
farnaut live do "依次点击保存和复核，核对每一步的界面变化"
farnaut live stop
```

每个会话最多 32 个目标，每批最多 12 步。每个目标最多尝试点击一次。窗口或进程变化、目标不唯一、预期标记已存在或结果不确定时中断。查看返回的 `batches` 和实际画面。工具回执仅证明标记出现。停止后无法撤回已发出的点击。一次只接受一条 `do` 指令。

## Python SDK

```python
from farnaut_live import Live

live = Live(session="review")
state = live.start(region=(100, 200, 800, 450), seconds=45)
if not state["ok"]:
    raise RuntimeError(state["error"])
try:
    print(live.frame("first.jpg"))
    print(live.frame("changed.jpg", wait_change=10))
finally:
    live.stop()
```

在已有采集会话中，Python 的 `live.do(goal, shell={"today": "Get-Date -Format yyyy-MM-dd"}, handoff=True)` 和 `live.reply(request_id, text, decline=False)` 使用相同的返回结构。调用会等待下一次求助或最终结果。也可直接调用 `live.do(goal, region=[100,100,1200,800], budget=120, allow=["windows","keyboard"], apps=["notepad"], shell={"open_editor":"Start-Process notepad.exe"})`。收到 `needs_help` 时按编号回复，禁止为同一任务重新调用 `do`。

需要持续处理求助时，调用 `live.do(goal, on_request=handle)`。SDK 收到问题自动确认 `thinking`，将请求字典交给回调。回调可用 `live.progress(request["id"], "executing")` 标记执行阶段，核对授权后执行，返回简短证据或用 `None` 拒绝。SDK 负责将结果发给 Live 并接收下一次请求，直到任务结束。回调抛出异常时停止采集。

## 开发与验证

从仓库根目录运行 `./install/Publish-Farnaut.ps1` 后，直接启动 `dist/win-x64/Farnaut.exe`。ARM64 使用 `-Runtime win-arm64` 和 `dist/win-arm64/Farnaut.exe`。每次构建都沿用对应架构的固定路径。发布包和校验清单放在 `dist/packages/`，旧版本和预览产物归入 `dist/history/`。

从仓库根目录运行 `python -m unittest api.live.test_sdk api.live.test_turn api.live.test_actions api.live.test_probe -v`。本地回环测试需要 Playwright Chromium。手动调试 WebRTC 可运行 `python api/live/probe.py`。默认画面为合成面板。开发页面的 `--live` 会计费，纯语音观察默认启用麦克风。生产 CLI 始终关闭麦克风。

Windows 端测试使用临时配对、独立端口、托盘启动和临时浮窗设置。真实桌面区域仅用于本地取图测试。设置 `FARNAUT_TEST_LIVE=1` 后才运行计费测试，发送合成面板，在独立窗口验证按钮。`test_live_owns_goal` 只下发一次自然语言目标，在模拟窗口中检查模型是否自行启动应用、点击播放、计时、提交和核验，主 Agent 不提供下一步指令。`test_live_notes_during_playback` 用模拟播放器与编辑器检查跨窗口操作，要求第一条记录在第 8 秒画面切换前写入，第二条在变化后写入。线上响应延迟会影响结果。

```powershell
$env:FARNAUT_TEST_EXE = (Resolve-Path dist/win-x64/Farnaut.exe).Path
$env:FARNAUT_TEST_UI = "1"
$env:FARNAUT_TEST_SCREEN = "1"
python -m unittest api.live.test_sdk.TraySDK api.live.test_online.OnlineTest.test_local_sequence api.live.test_online.OnlineTest.test_local_input api.live.test_online.OnlineTest.test_local_shell_input -v
```
