# Freefall Windows

**Windows 上的桌面 AI 助手：看得见屏幕、听得懂语音，也能在确认之后操作应用。**

![Freefall 桌面待命界面](docs/windows-desktop.png)

> 这是 DH0511 维护的 **Freefall Windows 定制版**。它基于 MIT 许可的
> [Freefall 上游项目](https://github.com/walidboulanouar/freefall) 继续开发，
> 不是上游官方发布，也不是 OpenAI 或 Skydive 的产品。这个页面是该 Windows
> 分支自己的说明；上游项目的版权和许可信息保留在 `LICENSE` 与提交历史中。

## 这个分支做了什么

- **一个不用开终端的 Windows 桌面窗口。** 从开始菜单打开 **Freefall 桌面**，
  在同一个窗口里选择屏幕窗口、确认数据发送、开始/停止实时对话、处理权限确认。
- **实时语音 + 屏幕对话。** 桥接 Qwen Omni Realtime 的 WebRTC 音视频通道，
  屏幕画面通过视频轨持续送进模型，不是“说完一句才截一次图”；也可以直接输入
  文字继续对话。
- **面向 Windows 的实际操作能力。** 进程内 UI Automation 读取前台应用的控件，
  使用原生 Invoke / Toggle / Value 模式操作；必要时回退到带 DPI 坐标映射的
  鼠标和键盘。包含中文控件匹配、截图编号定位、画框/箭头教学图层、长文本
  剪贴板输入以及 UIPI 提权窗口提示。
- **把安全和接管放在明面上。** 发送屏幕和麦克风前要同意；有风险的操作有逐步
  确认；连续两次 `Esc` 或 `Ctrl+Alt+Shift+Q` 可以紧急停止。桌面端也提供
  一键“免确认直跑”开关，但打开后会跳过安全确认，请只在了解风险时使用。
- **模型与密钥在界面里管理。** 可以分别选实时语音模型、任务规划/操作模型和
  连续卡住时的升级模型；DashScope、DeepSeek、Gemini、OpenAI 的 API Key 可在
  桌面端填写，使用 Windows DPAPI 保存在当前用户的本地目录，界面只显示是否已
  配置和掩码，不会回显明文。

上面这些是此分支在 Windows 端新增或重写的部分。Freefall 的基础 agent 架构、
共享协议、原有 macOS/Linux 代码和早期文档来自上游项目，不应当被当作本仓库
作者的原创工作。

## 快速开始

1. 在 [Releases](https://github.com/DH0511/freefall-windows/releases) 下载
   `Freefall-0.3.1-x64.msi` 并安装。
2. 从开始菜单启动 **Freefall 桌面**。也可以打开终端运行 `freefall app`。
3. 在 **API 密钥** 区域填入要使用的模型服务密钥并点“保存 API 密钥”。
   密钥填保存在本机当前 Windows 账户下（DPAPI 保护），不会写进源码或仓库。
4. 勾选“允许把屏幕画面和麦克风声音发送给已配置的实时模型”，点
   **开始实时对话**，然后直接说话；也可以把鼠标/键盘拿回来接管操作。

安装包需要 Windows 10/11 x64。它是未签名的本地自建 MSI，Windows SmartScreen
可能提示来源未知；请只从上面的 Releases 链接下载。当前安装包的 SHA-256 是
`C54620EEE5E53DE1169C137B694A70FD521AC9A2A00230AF4B36A78D89F980FB`。

## 模型和网络

- 实时音视频默认使用 `qwen-webrtc:qwen3.8-omni-flash-realtime`。
- 任务规划默认使用 `qwen3.8-flash`；可以在界面里选择更慢但更强的模型作为
  长时间卡住时的升级模型。
- 屏幕截图和麦克风声音会发给你配置的云端模型服务，以完成识别、规划或实时
  对话；使用这些服务可能产生费用。没有确认前不会开始共享；不填写 API Key
  时，相关功能不会工作。
- 对话日志默认关闭，可以在桌面窗口里显式勾选保存 JSON 记录。日志可能包含
  你说话的文字、屏幕文字摘要和操作记录，请不要公开分享这些文件。

## 现在能做到什么、还差什么

已经用真实 Windows 任务验证过：语音唤醒、Qwen WebRTC 实时屏幕和语音、原生
UIA 点击、计算器操作、记事本输入、标注图层、重启安装包和从开始菜单启动。

当前实时视频发送的是“最新一帧”的画面，帧率受变化检测和采样上限限制，**不是
60 fps 的桌面直播**；语音识别和视觉判断仍可能出错，所以保留了确认和紧急
停止。它不是 OSWorld 之类基准上的商业产品级完整替代品。详细的功能边界与
实现记录见 [`clients/windows/README.md`](clients/windows/README.md)。

## 从源码运行

源码安装需要 Python 3.11+（本版本主要用 Python 3.13 验证）。在仓库根目录：

```powershell
python -m venv .venv
. .\.venv\Scripts\Activate.ps1
pip install -e .
freefall app
```

打包 MSI 需要 Rust 客户端工具链、WiX 5 和 Windows 构建环境，完整说明见
[`clients/windows/README.md`](clients/windows/README.md) 的 Packaging 一节：

```powershell
pwsh clients/windows/packaging/build-msi.ps1 -HostPython python
```

测试入口可按功能运行 `pytest tests/test_desktop.py tests/test_api_keys.py`，
以及 `clients/windows` 的 Rust 测试；更详细的测试说明见 Windows 文档。

## 目录

- `src/freefall/` — 代理主程序、CLI、桌面 HTTP 窗口、实时语音/屏幕后端、
  Windows UIA/截屏/标注等 Python 实现。
- `clients/windows/` — Windows 原生客户端、打包脚本、安装器资源和说明。
- `clients/core/` — 与上游共享的 Rust 核心。
- `tests/`、`clients/*/tests/` — 自动化测试。
- `docs/` — 文档和本分支的桌面截图。

## 来源、署名和许可

本项目是 **Freefall** 的派生作品：

- 上游项目：[walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)
- 上游许可证：MIT，版权声明保留在 [`LICENSE`](LICENSE) 中。
- 本分支新增的修改、说明和截图：由 DH0511 维护；同样按 MIT 许可提供。
- 我们保留上游的 commit 历史，以便逐项追溯哪些是原有实现、哪些是本分支的
  改动。若发现署名或归属有遗漏，请先通过 Issue 指出，我们会更正。
