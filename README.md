# Freefall Windows

**A Windows-first desktop AI agent: it sees your screen, listens in real time, and asks before it acts.**

**Windows 桌面 AI 助手：实时看屏、语音对话，经你同意后操作应用。**

[![Windows 10/11 x64](https://img.shields.io/badge/Windows-10%2F11%20x64-0078D4?logo=windows11&logoColor=white)](https://github.com/DH0511/freefall-windows/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e)](LICENSE)
[![Release](https://img.shields.io/badge/release-v0.3.1-3b82f6)](https://github.com/DH0511/freefall-windows/releases/tag/v0.3.1)
[![Qwen WebRTC](https://img.shields.io/badge/Qwen-Omni%20Realtime%20WebRTC-8b5cf6)](clients/windows/README.md)

![15 秒看懂 Freefall Windows](docs/demo.gif)

<sub>15 秒演示：选模型和密钥 → 操作前确认 → 真实语音会话完成计算 → 和上游的差异。由本版本实际运行截图编排而成，不是界面特效。</sub>

## 如果你只有 30 秒

- **不用先学命令行。** 从开始菜单打开 **Freefall 桌面**：选模型、填 API Key、勾选同意、开始实时对话，再到确认弹窗，都在同一扇窗口里。
- **不是“一问一答截张图”。** 它把麦克风声音和最新屏幕画面送进 Qwen Omni Realtime 的 WebRTC 会话；真的跑过 Windows 计算器、记事本输入和原生控件操作。
- **有风险的一步会先停下来。** 操作前可以确认“允许一次”或拒绝；两次 `Esc` 或 `Ctrl+Alt+Shift+Q` 可急停。也提供一键“免确认直跑”开关——打开会跳过安全确认，请只在了解风险时使用。
- **不是把上游改个名。** 这是 MIT 许可的 [Freefall 上游项目](https://github.com/walidboulanouar/freefall) 的 Windows 分支：基础 agent 架构和早期 Windows 客户端来自上游；本分支把 Windows 桌面窗口、Qwen 实时音视频链路、UIA 操控、模型/密钥管理和确认体验补成一套能装、能开、能用的东西。
- **不吹“完整替代 Skydive”。** 查看下面的能力边界，再决定要不要下载。

## 和上游 Freefall 有什么不同

说清楚：**上游本身已经有跨平台的声音 + 屏幕 agent、多模型支持和很好的基础能力**；这个仓库不是从零重写。下面的表仅是本分支相对接手时上游 Windows 预览版的**工作重心差异**（上游也在持续更新，请以两边仓库的最新状态为准）。

| 维度 | 上游 Freefall | 本分支：Freefall Windows |
| --- | --- | --- |
| 主要入口 | macOS 原生应用为主，Windows/Linux 是 preview | Windows 10/11 x64 的桌面窗口，开始菜单 **Freefall 桌面**；也可用 `freefall app` 或 CLI |
| 实时链路 | 跨平台的声音和屏幕流式 agent，可接多种模型 | 在 Windows 端接通 **Qwen Omni Realtime WebRTC**：音频轨 + 屏幕视频轨 + 文字补充；实测“打开计算器，计算 7 加 8”得到 `15` |
| Windows 操作 | Rust 核心与 UI Automation 基础能力 | Python 侧重做前台 UIA：**原生 Invoke / Toggle / Value 模式**、失效控件再匹配、DPI 坐标映射、中文控件匹配、屏上画框/箭头教学、UIPI 提示 |
| 模型安排 | 多供应商、模型可配置 | **界面里直接选**实时模型、任务模型和“连续卡住时自动升级”模型；日常默认用 Qwen Flash，避免每次都上最贵的一档 |
| 密钥与账号 | 上游的权限与隐私设计 | **Windows DPAPI** 本机加密保存 API Key；窗口内只显示已配置/未配置；发送屏幕和声音前显式同意 |
| 安全及接管 | 上游自己的许可与确认模型 | 敏感操作逐次确认（允许一次 / 拒绝）、静音等待不会打断 Qwen、两次 `Esc` / 全局急停、可选的免确认直跑开关（明确标注风险） |
| 来源与许可 | MIT，原项目 | **MIT 派生分支**；保留上游版权声明和 commit 历史，新增修改与截图同样按 MIT 提供 |

这张表想回答的是**“为什么要另开一个仓库”**：如果你要 macOS 主线或上游的最新跨平台能力，请直接用上游；如果你要在 Windows 上从开始菜单打开、接 Qwen 实时音视频、并需要对每一步操作有可见确认，这个分支就是为这件事做的。

### 这一版怎样让 Flash 小模型“又快又准”

- **动作前后帧自检（Action Reflex）。** 动作执行后对比前后帧；若画面已变化，下一回合的提示会带上 `ACTION REFLEX`，阻止模型把同一成功动作再做一遍。
- **活动窗口智能裁剪（Auto-ROI）。** 只把当前前景窗口交给模型并自动映射回全屏坐标；遇到桌面、最大化窗口、系统壳窗口或自身窗口时自动退回整屏。可用 `auto_roi = false` 关闭。
- **Live / Guide 全模式统一 `#N` 编号直点。** 模型说“点 #3”会经元素表、失效控件检测与原生 UIA 路径执行，Guide 仍只画框不点击。
- **Windows 高频动作 0 秒直达。** “打开计算器 / 显示桌面 / 复制 / 粘贴 / 新建标签页 / 保存 / 撤销”等精确短语不调用模型，直接进入原有安全门与执行器。
- **语音确认。** Live 询问时可直接说“可以 / 允许一次 / 好”或“不对 / 拒绝 / 取消”，只认完整短句；模糊长句仍不会改变确认状态。
- **“做一遍就学会”的 Routine。** 桌面端在自动操作模式下可以勾选“记住这次流程”并命名；只保存由可见角色/名称描述的步骤，不记录原始坐标和密码值。下次说“运行 <名字>”即可回放；目标变了会交回规划器，不会盲点。也可以用 `freefall run --live --text ... --save-routine <名字>` 录制。
- **WGC 单窗口抗遮挡。** `--capture-backend wgc --privacy-window <应用>` 直接取该窗口的合成器表面；计算器被别的窗口完全挡住时，模型仍能看到计算器并通过原生 UIA 操作它。输出仍是显示坐标系的图，所以 #N 编号和鼠标兜底不需要改。
- **原生 WebView2 悬浮小窗。** 桌面窗口里点“打开悬浮小窗”会出现置顶、不抢焦点的 HUD，实时显示待命/对话/确认等状态、计时与急停快捷键；可单独关闭。
- **本地 Ollama 向导与新手游乐场。** 桌面端“检查本机 Ollama”会列出已安装模型，点一下写入本地 provider 配置供下次使用；“新手游乐场”有 3 个不会自动执行的小任务，用来熟悉模式选择、编号点击和确认流程。
- **Chromium 网页输入框可读。** Windows UIA 的 `AXEdit` 现在进入 `#N` 元素表，并读取控件的 HelpText 作为无标题输入框的名称；不再因为 Chromium 的 `IsOffscreen` 标记而整支剪掉可见网页的控件子树。已在真实 Chrome 页面验证能列出 `edit "想说的话"`、`edit "搜索内容"` 和 `button "发送"`。
- **Live 真手绘 × 工具日志。** 实时语音模型新增 `paint(points)` 工具：用 0–1000 屏幕坐标的 2–80 个点，通过原有安全门和 `act_lock` 真的按住鼠标左键画出一笔（先用 `act` 选画笔）；`draw` 仍然只是屏幕教学标注，不会往画布里落墨。每次 Live 工具调用（名称、参数、是否成功、耗时）现在会打印到本地日志并进入桌面「高级信息」，不再只留在内存里。桌面子进程补上 `-X utf8`，修复 `-I` 忽略 `PYTHONUTF8` 导致的中文乱码。
- **v1.0 小模型完全体升级。** 新增无文字纯图标 OpenCV 热区补盲（`#N button (icon)`）、点击无变化 2× 局部放大反射弧、Live 找控件失败回传 `#N` 列表自纠、纯原生深色 WebView2 主桌面窗口（收进系统托盘 + 窄栏停靠 + 位置记忆）、Routine「人工操作录制（看我做一遍）」与 `{input}` 参数化槽位、扩展后台免鼠标 UIA Pattern 与防误点遮挡保护，并裁剪冗余依赖将 MSI 缩减约 20.8 MB。

![原生 WebView2 悬浮小窗](docs/hud-windows.png)

当前安装包大小 **93,013,981 字节**，SHA-256：

```text
89E419151EA3C170CABE77CD1B6A9AE04089247A169B166CA5885CC4FCD5FE9B
```

## 快速开始

1. 在 [Releases](https://github.com/DH0511/freefall-windows/releases) 下载 [`Freefall-0.3.1-x64.msi`](https://github.com/DH0511/freefall-windows/releases/download/v0.3.1/Freefall-0.3.1-x64.msi) 并安装。
2. 从开始菜单启动 **Freefall 桌面**（也可以打开终端运行 `freefall app`）。
3. 在 **API 密钥** 区域填入要用的模型服务密钥并点“保存 API 密钥”。密钥只保存在当前 Windows 用户的本地目录里，由 DPAPI 加密，不会写进源码或仓库。
4. 勾选“允许把屏幕画面和麦克风声音发送给已配置的实时模型”，点 **开始实时对话**，然后直接说话；也可以把鼠标和键盘拿回来自己接管。

安装包需要 **Windows 10/11 x64**。它是未签名的本地自建 MSI，Windows SmartScreen 可能提示来源未知；请只从上面的 Releases 链接下载。当前安装包大小 **93,013,981 字节**，SHA-256：

```text
89E419151EA3C170CABE77CD1B6A9AE04089247A169B166CA5885CC4FCD5FE9B
```

## 模型、费用和隐私

- 实时音视频默认使用 `qwen-webrtc:qwen3.8-omni-flash-realtime`。
- 任务规划默认使用 `qwen3.8-flash`；可以在界面里选择更强的模型作为长时间卡住时的升级模型。
- 屏幕截图和麦克风声音会发给你配置的云端模型服务，以完成识别、规划或实时对话；使用这些服务可能产生费用。没有确认前不会开始共享；不填 API Key 时，相关功能不会工作。
- 对话日志默认关闭，可以在桌面窗口里显式勾选保存 JSON 记录。日志可能包含你说话的文字、屏幕文字摘要和操作记录，请不要公开分享这些文件。

## 现在能做到什么、还差什么

已经用真实 Windows 任务验证过：Qwen WebRTC 实时屏幕和语音、计算器操作、记事本输入、原生 UIA 点击、画框提示、截图编号定位、重启安装包和从开始菜单启动。本版另外加入了活动窗口智能裁剪、动作前后帧自检、Live 截图编号直点、Windows 高频短语 0 秒直达、语音确认、Routine 录制回放、WGC 单窗口抗遮挡捕获、原生 WebView2 悬浮小窗、Ollama 向导和新手游乐场。三期相关的 **331 项自动化测试通过**；后续又补了 Chromium 输入框读取、Live 真手绘和工具日志。最新全仓测试（Python 3.13 + 安装版依赖）exit 0，**5,379 项通过、118 项跳过**。还做了 WGC 遮挡截屏、真实 Chrome UIA、真实 UIA 输入、Routine 回放与安装版 HUD 实际窗口验证；没有重跑 OSWorld 或宣称长期稳定性。

**限制也要说清楚：** 当前视频轨发的是“最新一帧”的屏幕画面，帧率受变化检测和采样上限限制，并不是 60 fps 的桌面直播；语音识别和视觉判断仍可能出错，所以保留了确认和紧急停止。它不是 OSWorld 之类基准上的商业产品级完整替代品。更细的功能边界、打包和验证记录见 [`clients/windows/README.md`](clients/windows/README.md)。

## 从源码运行

源码安装需要 Python 3.11+（本版本主要用 Python 3.13 验证）。在仓库根目录：

```powershell
python -m venv .venv
. .\.venv\Scripts\Activate.ps1
pip install -e .
freefall app
```

打包 MSI 还需要 Rust 客户端工具链、WiX 5 和 Windows 构建环境；完整说明见 [`clients/windows/README.md`](clients/windows/README.md) 的 Packaging 一节：

```powershell
pwsh clients/windows/packaging/build-msi.ps1 -HostPython python
```

测试入口可按功能运行 `pytest tests/test_desktop.py tests/test_api_keys.py`，以及 `clients/windows` 的 Rust 测试；更详细的测试说明见 Windows 文档。端到端 UIA/Live 测试请使用正常权限的 Python，不要用继承低完整性级别（Low integrity）的隔离 venv。

## English at a glance

**Freefall Windows** is an MIT-licensed Windows x64 fork of [Freefall](https://github.com/walidboulanouar/freefall). Upstream is a cross-platform voice-and-screen agent with multi-provider support. This fork focuses on the Windows desktop experience:

- a Start-menu **Freefall 桌面** window that brings models, API keys, consent, confirmations and logs together — no terminal detour required;
- a real **Qwen Omni Realtime WebRTC** channel carrying microphone audio and live screen frames (latest-frame video, not a 60 fps desktop stream), plus typed follow-ups;
- Windows-native control work: in-process UI Automation, native Invoke / Toggle / Value actions, DPI-mapped mouse fallback, Chinese control matching, on-screen guidance, and UIPI hints;
- model presets with an optional escalation model after repeated stalls;
- DPAPI-protected local API keys, a consent gate before sharing, per-action confirmation, and emergency stop via double `Esc` or `Ctrl+Alt+Shift+Q`.

**Install (Windows 10/11 x64):** download the MSI from [Releases](https://github.com/DH0511/freefall-windows/releases), install, open **Freefall 桌面** from the Start menu, add a model API key, tick consent, and start a live conversation. The MSI is unsigned; only download it from this repository’s Releases page. The demo GIF above is a five-slide compilation of screenshots from an actual run of this build, not a recorded animation.

**Honest limits:** expected latency, vision mistakes and guardrails still matter; the screen video track is latest-frame rather than high-framerate streaming; there is also a clearly-labelled one-click bypass of confirmations for local experimentation. See [`clients/windows/README.md`](clients/windows/README.md) for implementation and validation details.

## 目录

- `src/freefall/` — 代理主程序、CLI、桌面 HTTP 窗口、实时语音/屏幕后端、Windows UIA / 截屏 / 标注等 Python 实现。
- `clients/windows/` — Windows 原生客户端、打包脚本、安装器资源和说明。
- `clients/core/` — 与上游共享的 Rust 核心。
- `tests/`、`clients/*/tests/` — 自动化测试。
- `docs/` — 文档、桌面截图和 `demo.gif` 演示。

## 来源、署名和许可

本项目是 **Freefall** 的派生作品：

- 上游项目：[walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)
- 上游许可证：MIT，版权声明保留在 [`LICENSE`](LICENSE) 中。
- 本分支新增的修改、说明和截图由 DH0511 维护，同样按 MIT 许可提供。
- 我们保留上游的 commit 历史，以便逐项追溯哪些是原有实现、哪些是本分支的改动。若发现署名或归属有遗漏，请先通过 Issue 指出，我们会更正。
- 本仓库不是上游官方发布，也不代表 OpenAI、Skydive 或 Qwen 的官方产品。

<details>
<summary>查看更早的桌面截图</summary>

![Freefall 桌面待命界面](docs/windows-desktop.png)

</details>
