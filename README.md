# ![FARNAUT — Every machine within reach.](docs/assets/farnaut.svg)

[简体中文](README.zh-CN.md) · [Download](https://github.com/danzig233/farnaut/releases/latest) · [Agent SKILL](skills/farnaut/SKILL.md) · [MIT License](LICENSE.txt)

**Farnaut lets you and your AI agent control a Windows PC from macOS or Linux.** Pair once with the Windows tray app. One CLI handles both the terminal and the desktop.

| Capability | What you can do |
| --- | --- |
| Terminal & files | Keep a PowerShell session open across commands, run builds and transfer files. |
| Desktop & web | Arrange windows, find controls by name, fill fields, click buttons and check the result. Use window messages for pointer actions without moving the system cursor. |
| Agent context | Read a compact desktop status, request only UI changes, track active tasks in the tray and follow the current step in an optional floating window. |
| Vision | Wait for visual changes, review recent frames and inspect small text at native resolution. Use screenshot coordinates across displays with different scaling. |
| Video | Stream or record a region with adjustable quality and a frame rate that adapts to the connection. |
| [Live (Beta, optional)](api/live/README.md) | Delegate a complete task to Live. It operates the desktop, verifies results and asks your agent for help when needed. |

The portable Windows x64 and ARM64 builds include .NET. The controller requires Python 3.10+. Only Live needs the `live` extra and an OpenAI API key.

Released under the [MIT License](LICENSE.txt) © 2026 DANZIG MOE.
