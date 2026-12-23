# ![FARNAUT — Every machine within reach.](docs/assets/farnaut.svg)

**Farnaut（远航者）** 让你和 AI Agent 从 Mac 或 Linux 终端控制自己的 Windows 电脑。双击启动 Windows 托盘程序，配对一次，之后只用 `farnaut`。可以保持 PowerShell 会话，按控件名操作应用，在不同缩放比例的屏幕上定位，也可以只录制需要观察的区域。

```bash
farnaut shell 'Get-Date'
farnaut observe --limit 8
farnaut screenshot desktop.jpg --max-side 1280 --quality 65
farnaut record 5 --region 100 200 640 360
```

## 第一次连接

### Windows 被控端

1. 在 [GitHub Releases](https://github.com/danzig233/farnaut/releases/latest) 按 **Windows 电脑**的处理器下载 `farnaut-win-x64.zip` 或 `farnaut-win-arm64.zip`。解压到新文件夹，双击 `Farnaut.exe` 启动托盘程序。日常使用只需这个入口，程序自带 .NET 运行时，无需注册 Windows 服务。
2. 在首次设置窗口里选 Mac 能访问的 Windows 局域网 IP。默认的 `127.0.0.1` 只接受本机连接。跨机器连接请选具体的私网地址，程序会自动生成 HTTPS 证书。
3. 勾选 **Enable interactive terminal** 开启交互终端。需要操作管理员窗口或运行管理命令时，勾选 **Ask Windows for administrator access at launch**，点击 **Save and start**，在 Windows 上确认 UAC 提示。
4. 在 Windows 右下角的系统托盘找到带米白色星环的橙色行星图标。如果没看到，展开隐藏图标。右键 Farnaut，选择 **Copy connection code**。通过可信渠道将连接码传到 Mac。

### Mac / Linux 控制端

需要 Python 3.10 或更高版本和 pipx。首次使用时获取源码，已有源码可直接在仓库根目录执行最后两条命令。运行 `farnaut connect` 后按提示粘贴连接码，输入不会回显。

```bash
git clone https://github.com/danzig233/farnaut.git
cd farnaut
pipx install ./skills/farnaut
farnaut connect
```

执行 `farnaut info` 确认连接。`isAdministrator` 表示 Windows 端当前权限，`terminalEnabled` 表示能否进入交互终端。

**配对只需做一次。** 连接码包含地址、证书指纹和可重复使用的 API 密钥。客户端先核对证书，再验证密钥，将当前连接保存在 `~/.config/farnaut/`。同一台 Mac 上的同一用户下次可直接操作。重新运行 `farnaut connect` 会切换当前目标。

**请把连接码当作密码。** 持有者能以 Windows 程序的权限执行命令和控制桌面。避免把连接码放进聊天、脚本、截图或版本库。粘贴后清理剪贴板及其历史记录。仅在可信网络使用，防火墙只放行控制端需要的访问，默认 TCP 端口为 17171。托盘的 **Stop Service** 可停止连接。

### 从 Clawdos 升级

1. 退出旧托盘程序。如果之前用作 Windows 服务，先停止旧服务，避免两个进程占用同一端口。解压新版并启动 `Farnaut.exe`。无须卸载旧版或删除旧目录。
2. 在仓库根目录运行 `pipx install ./skills/farnaut`，再运行 `farnaut info`。确认目标和权限正确后使用新版 [SKILL.md](skills/farnaut/SKILL.md)。脚本中的命令改为 `farnaut`，环境变量前缀改为 `FARNAUT_`。
3. 已有配对可继续使用。Windows 优先读取新版配置，其次原地使用旧 EXE 同目录下的 `Clawdos\clawdos-config.json`（新旧 EXE 放在一起时）或 `%LOCALAPPDATA%\Clawdos\clawdos-config.json`。旧版便携配置放在其他目录时，可将 `FARNAUT_CONFIG` 指向原文件。保留同目录的证书和文件目录。

新配对写入 `~/.config/farnaut/`。还没有新配对时，控制端会从 `~/.config/clawdos/` 一起读取旧连接和证书，不复制密钥。旧的 `CLAWDOS_` 设置仅在对应的新变量未设置时生效。地址、密钥或证书已变更时，请重新运行 `farnaut connect`。

## 使用

### 看托盘就知道 agent 是否还在工作

任务开始后，行星图标右下角亮起**绿色圆点**，悬停显示 `Active (任务数)`。思考、等待、命令失败和结果校验期间都会保留。最后一个任务结束后恢复原图标。这个标记只表示 agent 是否还有工作，不会拦截本机输入。

| 时机 | agent 执行的命令 |
| --- | --- |
| 开始任务，包括 Shell 和文件操作 | `farnaut task start` |
| 中断后检查是否仍在进行 | `farnaut task status` |
| 验证结果、等全部操作结束并确认无需继续 | `farnaut task done` |

开始和结束可以安全重试。返回的 `sessionActive` 表示当前任务，`state` 和 `activeTasks` 表示整台电脑。并行任务各用一个 `FARNAUT_SESSION`，首个实际操作会自动点亮图标，配对、`info`、`context`、`stats` 和状态查询不会点亮。只给 agent 进程设置这个环境变量。没有环境变量时，普通命令不会留下标记，任务命令默认使用控制端的同一个任务，也可以在每条任务命令上加 `--session report42`。

任务状态只保存在 Windows 端内存里，不按空闲时间清除。agent 意外退出时，可用相同会话继续任务，或右键托盘选择 **Clear task indicators** 清除全部标记。清除标记不会中断命令、视频或桌面操作。停止服务或退出程序也会重置状态。

### PowerShell

```bash
farnaut shell
```

进入交互终端后，可以切换目录、设置变量、使用方向键和 Ctrl+C。调整 Mac 终端大小时会同步窗口尺寸。输入 `exit` 退出。每个连接对应一个 Windows 会话，断开会结束该会话。交互模式使用 [Windows ConPTY](https://learn.microsoft.com/windows/console/creating-a-pseudoconsole-session)，需要 Windows 10 1809 或以上版本和 macOS/Linux 终端。

单次命令直接写在 `shell` 后面。用单引号保护 PowerShell 的 `$` 和管道符。输出、错误和退出码可直接接入本地脚本。

```bash
farnaut shell 'Get-ChildItem | Select-Object Name, Length'
farnaut shell --timeout 60 'Get-Date -Format o'
printf 'hello' | farnaut shell '[Console]::In.ReadToEnd()'
```

单次命令各自独立，默认超时 30 秒，最长 120 秒，超时返回 124。标准输出和错误分别保留最多 1 MiB，超出部分标注截断。默认从第一个文件目录启动，可以用 `--cwd` 选择配置目录内的其他路径。关闭交互终端开关后，单次命令仍可使用。

agent 需要跨调用保留目录、变量和函数时，给任务起一个独立的会话名。下列三次调用使用同一个 PowerShell 进程。

```bash
farnaut shell --session report42 '$here = Get-Location'
farnaut shell --session report42 'Write-Output $here'
farnaut shell --session report42 'exit'
```

命名会话须在 Windows 托盘设置里启用交互终端。每台主机最多 4 个命名会话，同名会话共享状态，一次只接受一条命令。用 `Set-Location` 切换目录。此模式不接受管道输入。命令超时、请求中断、执行 `exit` 或空闲约 10 分钟后会话结束，再用同名会话将重新启动。

### 让 agent 按控件操作

先用 `farnaut focus` 选定目标窗口。运行 `farnaut observe` 读取前台窗口的可见控件，默认最多 16 条。已知名称时用 `farnaut observe --find '文件名'`。例如得到以下结果。

```json
{"role":"Edit","name":"文件名","type":"@721"}
```

执行 `farnaut type @721 '记录.txt'` 替换该输入框的完整值。执行 `farnaut wait --control '保存'` 等待出现可用的匹配项。如果唯一的目标按钮返回 `"click":"@722"`，用 `farnaut click @722`。只有预期该窗口会被关闭时才加 `--wait-close`。编号由 Windows 端生成，例子中的编号须换成实际返回值。

- `observe --limit 40` 最多返回 40 项。`more: true` 表示结果不完整。只为支持相应操作且可用的控件返回操作编号，跳过标记为密码的输入框。显式观察仍可能包含文档标题、控件标签等隐私信息。
- 操作编号最多保留 2 分钟，执行前重新核对前台窗口和控件。窗口切换、目标变化或编号过期后重新观察。应用没有提供可用的 UI Automation 控件时，使用下方的截图定位。
- `wait --control '已完成'` 按名称子串等待控件或提示文字。默认等 10 秒，`--timeout` 可设 1 到 30 秒。`wait --stable` 检查前台控件结构和焦点约 400 毫秒无变化，无法判断动画是否结束。保存或发送后仍需验证具体结果。
- `click @722 --wait-close` 最多等 5 秒。返回 408 时点击已发出。检查是否出现新对话框或操作已完成，避免重复提交。

#### 增量观察和结果校验

```bash
export FARNAUT_SESSION=report42
farnaut observe
farnaut observe --web
farnaut wait --control '正在保存' --gone
farnaut wait 0x00120304 --gone
```

每个任务使用唯一的对话 ID，也可以每次指定 `observe --session report42`。首次返回 `controls`，包括可用的 `enabled`、`focused`、`checked`、`selected` 和 `expansion`。后续 `delta: true` 只列出 `added`、`removed` 和 `changed`，其中变化项用 `after` 替换 `before`。未列出的集合为空。按控件身份比较，编号仅用于当次操作。窗口、观察范围、扫描完整性或 90 秒基线发生变化时返回完整视图。模型丢失历史时用 `farnaut observe --full`。不指定会话时每次都返回完整视图。

`--web` 只取 UIA 暴露的文档区域。浏览器无法提供文档结构时可改用普通观察或区域截图。等待控件消失要求前台窗口保持不变。等待窗口消失优先指定具体句柄。

普通窗口优先使用控件编号或独立窗口消息。自绘界面、画布和缺少可访问控件的应用，直接截取指定区域，按图内坐标操作，再截取相同区域验证结果。空的未筛选文本观察会提示 `next=screenshot`，由模型决定何时截图和取哪个区域。桌面没有额外的 Agent 图标或光标，系统托盘仍保留 Farnaut 的管理入口。

输入命令和批量操作支持 `--verify '导出完成'`，在最后一步后最多等待 5 秒。选择操作前尚未出现的唯一结果标签。错误中的 `outcome` 表示请求的执行情况。

| 返回值 | 应对方式 |
| --- | --- |
| `notExecuted` | 动作尚未发出。先修正目标或参数 |
| `executed` | 有步骤已执行。检查 `executedCount` 和实际结果 |
| `unknown` | 已尝试发送或连接中断。核对应用状态后再决定下一步 |

若 UIA 提供程序无响应，单次查询会返回部分结果或超时。其他窗口、截图和 Shell 可继续使用。

### 每轮上下文只加一条短状态

桌面输入、聚焦、控件观察、控件等待和截图的 JSON 结果可自动附上 `ctx`，例如 `app=notepad hwnd=0x00120304 focus=edit`。它包含进程、窗口句柄、粗略焦点类别以及可选的对话框和管理员标记。状态最多 84 个 ASCII 字符，读取它不会遍历控件、截图或读取标题、输入值和剪贴板。

需要在模型没有调用工具时同步桌面状态，由 agent 宿主把下面的命令加入每轮组装上下文的步骤。将 `task-42` 换成当前对话的唯一 ID，为该对话启动的所有 Farnaut 命令设置同一环境变量。

```bash
export FARNAUT_SESSION=task-42
farnaut context
```

将非空输出作为工具数据附到本轮请求。相同状态在 10 分钟内只输出一次，未连接或临时不可达时可跳过。也可以单次执行 `farnaut context --session task-42`。在已安装控制端包的 Python 环境中可复用连接，按轮调用 `Client().before_turn(session_id)`，它返回状态字符串或 `None`。

宿主没有接入这个步骤时，仍会收到桌面命令附带的状态。未指定对话 ID 时不去重。设置 `FARNAUT_CONTEXT=0` 可关闭。去重缓存只保存摘要。这一对话 ID 和 PowerShell 的会话名分别管理，互不影响。详见 [agent 使用指南](skills/farnaut/SKILL.md)。

托盘模式下，最近 5 秒内检测到本机设备活动时会附上 `local=mouse`、`local=keys` 或 `local=both`，状态不变时仍按会话去重。只使用设备类别和到期时间，不采集按键内容或指针轨迹。无设备句柄的输入可能没有提示。托盘 **Share recent input activity (5s)** 可在本次运行中关闭。活动仅供参考，普通键鼠事件不会暂停任务。

主动选择 **Pause desktop input** 或在注册成功时按 **Ctrl+Alt+Pause** 才会暂停桌面输入，用 **Resume desktop input** 恢复。已发给应用的动作无法撤回。桌面暂停不影响 Shell、文件和只读观察。需停止所有远程访问时使用 **Stop Service**。

### 视觉辅助

```bash
farnaut observe --layout --out views
farnaut observe --visual --region 100 200 800 480 --out views
farnaut observe --ocr --region 100 200 800 480
```

- `--layout` 用 UIA 绘制可交互控件、分组和状态，默认长边 768。拥挤时优先显示焦点和可操作项，`skipped` 表示省略的标签数。操作只用编号，布局图坐标不可点击。
- `--visual` 在 Windows 端一次采集，返回带标记的 JPEG 概览和原分辨率 PNG 局部。优先根据指定编号、弹窗、焦点或最近点击选取。使用 `--visual @721` 指定当前控件，编号无效时停止。区域较小时仅返回一张局部。默认选择目标所在显示器，支持 `--monitor` 或 `--region` 限制范围。
- 有会话时，视觉观察可复用前一轮的图像。布局和目标范围保持一致时，返回局部变化或空的 `images`。检测到窗口、显示器或 DPI 变化，基线不存在或本地文件被删除时重新采集概览。图像各自有独立的 `frame`。如果模型已看不到之前的图，加 `--full`。图片默认保存到当前目录，`--out` 指定目录。
- `--ocr` 必须指定区域。Windows 使用本机 OCR 语言包，返回 `source=ocr` 的文字和估计位置。OCR 结果没有可操作编号。只有显式请求图片才会传输图片。

### 桌面和窗口

```bash
farnaut windows
farnaut wait notepad --timeout 10
farnaut focus notepad
farnaut screenshot desktop.png
farnaut click 450 320 --count 2
farnaut click 450 320 --button right
farnaut move 300 200
farnaut drag 100 200 480 320 --duration 400
farnaut scroll -3
farnaut keys ctrl+shift+s
farnaut type '中文和 emoji 👋'
```

- `focus` 和 `wait` 可用进程名、部分标题或窗口句柄。命中多个窗口时，从 `farnaut windows` 选择具体的 `hwnd`。
- 坐标操作使用窗口消息和独立的软件指针。通过 `info` 的 `agentPointer` 查看最近位置，`cursorX`、`cursorY` 仍是系统光标。Farnaut 不会调用系统鼠标注入或移动系统光标。请同时更新两端，旧 Windows 端会拒绝新 CLI 的坐标操作。
- 软件指针作用于可见窗口的客户区。建议指定 `--hwnd`，窗口被遮挡或改变时先重新观察。拖拽限单个窗口，组合键仅支持 Ctrl 和 Shift。未指定滚动坐标时使用同一前台窗口中上次的软件指针位置，否则使用窗口中心。应用可能忽略消息、改变焦点或主动捕获鼠标，投递成功不保证产生预期效果。优先使用 `click @编号`，必要时用 `--verify` 检查结果。普通键盘命令仍发送到系统焦点。
- 默认截主屏。通过 `farnaut info` 查看各显示器的物理范围、索引和 `dpiScale`。坐标、窗口边界和 `--region X Y 宽 高` 均使用 Windows 虚拟桌面的物理像素，副屏允许负坐标。区域必须完整落在一块屏幕内，不能同时指定 `--monitor`。
- `scroll` 按滚轮格数计量，负数向下。`keys` 发送组合键，`type` 默认直接输入 Unicode。仅在应用不接受直接输入时使用 `--clipboard`，会暂用剪贴板并尽量还原纯文本，富文本格式可能丢失。
- 桌面操作要求 Windows 处于已登录、未锁屏的交互会话。Windows 服务模式不能操作登录用户的桌面。管理员权限也不能代替本机确认 UAC 安全桌面的提示。

### 缩放、画质和按图定位

```bash
farnaut screenshot view.jpg --monitor 1 --max-side 1280 --quality 65
farnaut screenshot detail.png --region 100 200 640 360
```

截图返回 `width`、`height`（文件像素尺寸），`x`、`y`、`desktopWidth`、`desktopHeight`（原始桌面范围），以及 `bytes` 和短期有效的 `frame`。例如第一张图的 `frame` 为 `ab12cd34ef56`，要点击图中像素 (118, 73)，执行以下命令。

```bash
farnaut click 118 73 --from ab12cd34ef56
```

服务端会自动换算裁剪、缩放和副屏偏移，**无需乘 Windows 缩放比例**。请以文件的实际像素尺寸定位，留意聊天界面或看图软件可能再次缩放。`move`、`drag` 和指定坐标的 `scroll` 同样支持 `--from`。编号最多保留 2 分钟，前台窗口或对应屏幕的位置、尺寸、缩放改变后会拒绝操作。同一窗口内容仍可能移动，画面变化后请重新截图。

| 用途 | 建议 |
| --- | --- |
| 看布局、检查操作结果 | `--max-side 1280 --quality 65` |
| 慢网络，只看局部变化 | `--region 100 200 640 360 --quality 45` |
| 看小字、像素细节 | 指定 `.png`，不加 `--quality` 或 `--max-side` |

默认截图是 `screen.jpg`。JPEG 传输质量为 1 到 100，截图和操作后截图默认 75，视频默认 65。`--max-side` 限制长边，图片范围为 64 到 16384，视频为 64 到 1920。裁剪、缩小和压缩都在 Windows 端完成。

### 录屏和实时预览

```bash
farnaut record 5
farnaut record 8 --region 100 200 640 360 --quality 55 --out demo.mp4
farnaut record 5 --monitor 1 --fps 3 --max-side 960
farnaut stream
```

`record 5` 录制 5 秒，在控制端当前目录保存带时间戳的 H.264 MP4。使用 `--out demo.mp4` 指定文件名，已有文件不会被覆盖。录制时长为 1 至 300 秒。录制中断时会丢弃未完成的文件。

`stream` 打开只读预览窗口。按 Esc、关窗口或在终端按 Ctrl+C 停止。要在预览时操作桌面，可以在另一个终端执行键鼠命令。Windows 托盘会提示正在共享，右键 **Stop video** 可结束全部录制和预览，其他功能保持运行。

- 录制默认从每秒 5 帧开始，根据发送和刷新到网络的耗时在每秒 1 到 8 帧之间调整。传输变慢时降帧，恢复后逐步升帧。相同画面通常每秒只传一次。MP4 按时间戳记录画面持续时间。预览默认每秒 10 帧。两个命令都可用 `--fps 3` 固定目标帧率，取值 1 到 15。
- 录制和预览均支持 `--region`、`--monitor`、`--quality` 和 `--max-side`。最多两个视频连接并行。保持比例并适配 H.264 所需的偶数尺寸。精确点击请使用新截图。
- 视频只包含桌面和鼠标，无音频。Windows 端按需发送 JPEG 帧，控制端负责预览与编码。Farnaut 不会自动把画面发给模型。需要本地程序消费连续画面时，用 `farnaut stream --stdout --fps 1` 接管道，输出为连续的 MJPEG 二进制帧。
- `capturedFrames` 为收到的帧数，`jpegBytes` 是这些帧的总字节数。`adaptive` 为真时，`fps` 为实际平均传输帧率。固定帧率下，`repeatedFrames` 表示为维持时长补上的帧数。
- `farnaut record 5 --keyframes steps --region 100 200 640 360` 将最多 24 张关键帧和含毫秒时间戳的 `index.json` 保存到新目录。控制端按内容变化筛选，减少静止画面和重复小动画。加 `--out demo.mp4` 可同时保留视频。采样间隔内的短暂提示可能漏掉，关键操作仍需独立验证。
- `farnaut stats` 查看本次 Windows 服务启动后的采集、编码、视频写入和动作汇总耗时。写入耗时包含传输阻塞，不能代表端到端延迟。真实模型输入 Token 须从模型响应的用量字段单独获取。

### 多步操作和结果检查

```bash
farnaut batch 'keys ctrl+a' 'type "hello world"' 'pause 200' 'keys end' --out after.jpg
```

`batch` 按顺序执行同一套输入命令。`pause` 的单位是毫秒。参数会在执行前统一检查。运行中发生错误时返回已执行数量和从 0 开始的失败位置。单次或批量输入都可以加下列选项。

| 选项 | 用途 |
| --- | --- |
| `--hwnd 0x00120304` | 每步开始前检查前台窗口。请替换成实际句柄 |
| `--out after.jpg` | 保存操作后的 JPEG 截图，命令只输出路径和元数据 |
| `--after 350` | 配合 `--out` 设置截图延迟，默认 200 毫秒 |
| `--monitor 1` | 选择操作后截图的显示器 |
| `--quality 65 --max-side 1280` | 控制操作后截图的 JPEG 质量和长边 |

操作后截图覆盖整个选定显示器。如需限制范围，请省略 `--out`，另用 `screenshot --region` 检查。操作后截图的 `afterCapture.frame` 同样可用于 `--from`。

### 文件

```bash
farnaut ls
farnaut mkdir reports
farnaut put local.txt reports/note.txt
farnaut get reports/note.txt copy.txt
farnaut mv reports/note.txt reports/final.txt
```

远端路径相对于 Windows 配置的文件目录，`--root 1` 指定第二个目录。上传和移动默认拒绝覆盖。删除命令 `farnaut rm` 会永久删除目标，删除目录需要 `--recursive`。文件目录只约束文件接口和 Shell 初始路径，不能隔离命令执行或桌面操作。

## 设置与排错

- 托盘的 **Connection settings...** 可修改地址、交互终端和管理员启动设置。保存会重启程序并结束已有会话。
- 双击 EXE 会使用托盘模式。`--console` 用于前台调试和自动测试，Windows 服务也不显示托盘图标。图标由 Windows 端显示，Mac 端仅在执行命令时连接。
- **Open configuration folder** 打开配置目录。默认是 `%LOCALAPPDATA%\Farnaut`，包括 `farnaut-config.json`、文件目录和证书。私钥 `.pfx` 留在 Windows 本地。手工修改配置后退出并重新启动。
- 无法连接时，检查两端网络、监听地址和防火墙。IP、端口、密钥或证书改变后，重新复制连接码并运行 `farnaut connect`。证书有效期为一年，到期后按启动提示更换。
- 密钥泄露时先停止服务，替换配置中的 `apiKey` 为新的随机长密钥，重启后重新配对。Windows 端的 `shellAllowList` 为 `null` 时使用内置列表，空数组禁用 Shell 接口。允许 PowerShell 代表允许以该用户身份执行任意命令。
- 可用 `FARNAUT_CONFIG` 指定配置文件。未指定时先检查 EXE 旁的 `Farnaut\farnaut-config.json`，再检查用户配置目录。空密钥、旧示例密钥和 `0.0.0.0` 不再接受。

## 开发与发布

在 Windows 开发机上安装 .NET 10 SDK，在仓库根目录运行发布脚本。默认生成 x64，传入 `-Runtime win-arm64` 可以生成 ARM64。发布目录 `dist/` 包含独立 EXE、仅含该 EXE 的 ZIP 和 SHA-256 校验文件。发布包不携带真实配置。

```powershell
.\install\Publish-Farnaut.ps1
```

在安装了控制端依赖的 Windows Python 环境中运行下列测试。集成测试在临时目录和回环端口启动独立进程，不发送实际桌面输入。

```powershell
$env:FARNAUT_TEST_EXE = (Resolve-Path .\dist\win-x64\Farnaut.exe).Path
python -m unittest api.test_cli api.test_video api.test_host
dotnet run --project api/Checks/Checks.csproj
```

默认视频测试使用合成帧。显式设置 `FARNAUT_TEST_SCREEN=1` 会额外验证真实桌面流，仅通过本机回环连接检查帧和时序，不保存画面。设置 `FARNAUT_TEST_UI=1` 后会在各屏幕打开临时测试窗口，操作控件、截图并验证独立指针，测试时请暂时停止手动操作。独立的 .NET 检查覆盖传输降帧、负坐标和区域边界。

在 UI 测试中设置 `FARNAUT_TEST_OCR=1` 额外检查自绘文字，`FARNAUT_TEST_STALL=1` 检查应用阻塞，`FARNAUT_MEASURE=1` 输出表单观察的响应体字节数和本地调用耗时。测试窗口失去焦点时会终止对应操作。

跨模型验收时，每次尝试在 JSONL 中独立记录 `model`、`task`、`mode`、`trial`、`success`、`misclicks`、`inputTokens`、`bytes` 和 `ms`。同一轮的重试和补图沿用原 trial，按顺序追加。执行 `python api/measure_views.py trials.jsonl` 按模型、任务和观察方式汇总，失败尝试计入成本。该脚本只读取本地记录，不会上传画面。

[MIT License](LICENSE.txt)
