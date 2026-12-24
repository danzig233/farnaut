# ![FARNAUT — Every machine within reach.](docs/assets/farnaut.svg)

[English](README.md) · [下载](https://github.com/danzig233/farnaut/releases/latest) · [Agent 操作指南](skills/farnaut/SKILL.md) · [MIT 许可](LICENSE.txt)

**Farnaut 让你和 AI Agent 从 Mac 或 Linux 操作 Windows 电脑。** 与 Windows 托盘程序配对一次，就能用同一个命令行工具控制终端和桌面。

| 能力 | 可以做什么 |
| --- | --- |
| 终端与文件 | 保持 PowerShell 会话，连续执行命令、构建项目、传输文件。 |
| 桌面与网页 | 排列窗口，按名称查找控件、填写表单、点击并校验结果。通过窗口消息操作鼠标，无需移动系统光标。 |
| Agent 上下文 | 读取简短的桌面状态，只获取变化的控件，在托盘查看任务状态，也可开启浮窗查看当前操作。 |
| 视觉定位 | 等待画面变化、回看最近几秒、用原分辨率核对小字。支持 OCR 和多屏缩放下的截图坐标。 |
| 实时画面与录制 | 只预览或录制指定区域，画质可调，帧率可随网络状况自动调整。 |
| [Live（Beta，可选）](api/live/README.md) | 一次委派完整任务，Live 自主操作和核验，遇到困难向主 Agent 求助。 |

Windows x64 和 ARM64 便携版自带 .NET，控制端需要 Python 3.10 或更高版本。仅 Live 需要安装 `live` 扩展并配置 OpenAI API Key。

项目采用 [MIT 开源许可](LICENSE.txt) © 2026 DANZIG MOE。
