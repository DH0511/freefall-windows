"""A tiny WebView2 heads-up display for the Windows desktop app.

The HUD is a real WebView2 window, separate from the main desktop page.  It
polls the same loopback state endpoint, stays above normal windows, does not
take focus, and has its own close control.  WebView2 is present on Windows
10/11 with Microsoft Edge; the small SDK wrappers are bundled with this fork
so the HUD does not need a browser tab or a separate installation.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _asset_dir() -> Path:
    return Path(__file__).resolve().parent / "assets" / "webview2"


def available() -> bool:
    """Whether the bundled WebView2 host can be started on this machine."""
    directory = _asset_dir()
    return sys.platform == "win32" and all(
        (directory / name).is_file()
        for name in (
            "hud_host.ps1",
            "Microsoft.Web.WebView2.Core.dll",
            "Microsoft.Web.WebView2.WinForms.dll",
            "WebView2Loader.dll",
        )
    )


def desktop_available() -> bool:
    """Whether the bundled native WebView2 main desktop host is available."""
    return available() and (_asset_dir() / "desktop_host.ps1").is_file()


def start_desktop_host(
    url: str,
    log_path: str | os.PathLike[str] | None = None,
    *,
    icon_path: str | os.PathLike[str] | None = None,
) -> subprocess.Popen[bytes]:
    """Launch the native dark-titlebar WebView2 window for the main desktop UI."""
    if not desktop_available():
        raise RuntimeError("bundled WebView2 desktop host files are missing on this platform")
    directory = _asset_dir()
    if log_path is None:
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".freefall") / "Freefall"
        root.mkdir(parents=True, exist_ok=True)
        log_path = root / "desktop_webview.log"
    argv = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-STA",
        "-File",
        str(directory / "desktop_host.ps1"),
        "-Url",
        url,
    ]
    if icon_path:
        argv += ["-IconPath", str(icon_path)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with open(log_path, "ab") as log:
        return subprocess.Popen(
            argv,
            cwd=str(directory),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            creationflags=flags,
        )


def start_hud(url: str, log_path: str | os.PathLike[str] | None = None) -> subprocess.Popen[bytes]:
    """Launch the native HUD process for ``url`` and return it.

    ``url`` is the token-protected ``/hud`` page on the loopback desktop server.
    A log is deliberately written outside the application directory: installed
    builds in Program Files must stay read-only to the normal user.
    """
    if not available():
        raise RuntimeError("bundled WebView2 HUD files are missing on this platform")
    directory = _asset_dir()
    if log_path is None:
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".freefall")
        root = root / "Freefall"
        root.mkdir(parents=True, exist_ok=True)
        log_path = root / "hud.log"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with open(log_path, "ab") as log:
        return subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-STA",
                "-File",
                str(directory / "hud_host.ps1"),
                "-Url",
                url,
            ],
            cwd=str(directory),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            creationflags=flags,
        )


def stop_hud(proc: subprocess.Popen[bytes] | None) -> None:
    """Best-effort close for a HUD process owned by the desktop server."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=1.5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def render_hud_page(token: str) -> str:
    return _HUD_PAGE.replace("__FF_TOKEN__", token)


_HUD_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="ff-token" content="__FF_TOKEN__">
<title>Freefall 悬浮小窗</title>
<style>
:root{color-scheme:dark;--bg:#0b1422;--text:#eaf2ff;--muted:#8da2ba;--blue:#6caeff;--green:#61dfaa;--amber:#ffc06d;--red:#ff8792}
*{box-sizing:border-box}html,body{margin:0;height:100%;overflow:hidden}
body{background:radial-gradient(360px 150px at 86% 0,#1c395d 0,transparent 70%),#0b1422;color:var(--text);font:13px/1.35 "Segoe UI","Microsoft YaHei",sans-serif}
.card{height:100%;border:1px solid #365472;border-radius:16px;padding:12px 15px 11px;background:linear-gradient(155deg,#101e31ee,#0a1220f6);box-shadow:0 12px 40px #0008, inset 0 1px #b9d7ff18;position:relative;overflow:hidden}
.card:after{content:"";position:absolute;right:-40px;top:-55px;width:150px;height:150px;border-radius:50%;background:#63a6ff13;pointer-events:none}
header{display:flex;align-items:center;gap:7px;color:#9dc2e9;font-size:10px;font-weight:700;letter-spacing:.13em;cursor:move;user-select:none}
.leaf{width:18px;height:18px;border-radius:6px;display:grid;place-items:center;background:linear-gradient(135deg,#4e98ff,#8660ff);color:#fff;font-weight:800;letter-spacing:0}
.spacer{flex:1}.close{border:0;background:#ffffff12;color:#b9cbe1;border-radius:6px;width:20px;height:20px;line-height:17px;font-size:15px;cursor:pointer}.close:hover{background:#ffffff24;color:#fff}
.main{display:flex;align-items:center;gap:8px;margin-top:6px}.dot{width:8px;height:8px;border-radius:50%;background:#667a91;flex:none}
.phase{font-size:18px;font-weight:750;letter-spacing:.02em}.timer{margin-left:auto;color:#8ba6c7;font:11px Consolas,monospace}
.live .dot{background:var(--green);box-shadow:0 0 12px var(--green)}.starting .dot,.stopping .dot{background:var(--amber);animation:pulse 1.1s ease-in-out infinite}.error .dot{background:var(--red)}.confirming .dot{background:var(--amber);box-shadow:0 0 12px #ffc06d99;animation:pulse .8s ease-in-out infinite}@keyframes pulse{50%{opacity:.35}}
.status{color:var(--muted);font-size:12px;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:calc(100vw - 28px)}
.strip{margin-top:8px;height:2px;border-radius:9px;background:#22354b;overflow:hidden}.strip i{display:block;width:34%;height:100%;border-radius:9px;background:linear-gradient(90deg,transparent,#64b0ff,#75eed5,transparent);animation:sweep 3.8s linear infinite}.idle .strip i{display:none}
@keyframes sweep{from{transform:translateX(-120%)}to{transform:translateX(350%)}}
.foot{display:flex;gap:8px;align-items:center;margin-top:4px;color:#607a96;font-size:10px}
</style></head>
<body class="idle"><div class="card">
  <header><span class="leaf">F</span><span>FREEFALL <span style="color:#6898c7">HUD</span></span><span class="spacer"></span><button class="close" id="close" title="关闭小窗">×</button></header>
  <div class="main"><span class="dot"></span><span class="phase" id="phase">连接中…</span><span class="timer" id="timer">00:00</span></div>
  <div class="status" id="status">正在读取 Freefall 状态…</div>
  <div class="strip"><i></i></div>
  <div class="foot"><span>Esc ×2 急停</span><span>·</span><span>Ctrl+Alt+Shift+Q</span><span class="spacer"></span><span id="mode"></span></div>
</div>
<script>
const token=document.querySelector('meta[name="ff-token"]').content;
const $=id=>document.getElementById(id);
const labels={idle:'待命',starting:'正在启动',live:'实时对话',stopping:'正在停止',error:'需要处理',done:'已完成'};
const modes={live:'实时语音 + 屏幕',drive:'自动操作',guide:'屏幕画框教学','dry-run':'仅规划预演'};
function setClass(c){document.body.className=c}
function tick(s){
  let cls=s.phase||'idle', label=labels[s.phase]||s.phase||'待命';
  if(s.confirm){cls='confirming';label='等你确认'}
  if(s.phase==='error'||s.config_error)cls='error';
  if(s.phase==='starting'||s.phase==='stopping')cls=s.phase;
  setClass(cls);
  $('phase').textContent=label;
  let text=s.status||'';
  if(s.confirm)text=(s.confirm.text||'有一步操作等你确认')+'（'+(s.confirm.seconds_left||0)+' 秒后自动取消）';
  if(s.config_error)text=s.config_error;
  $('status').textContent=text; $('status').title=text;
  let sec=Math.max(0,s.elapsed|0); $('timer').textContent=String(Math.floor(sec/60)).padStart(2,'0')+':'+String(sec%60).padStart(2,'0');
  $('mode').textContent=modes[s.mode]||'';
}
async function refresh(){
  try{const r=await fetch('/api/state',{headers:{'X-Freefall-Token':token},cache:'no-store'});tick(await r.json())}
  catch(e){setClass('error');$('phase').textContent='连接中断';$('status').textContent='桌面窗口已关闭，或连接暂时不可用。'}
}
setInterval(refresh,500);refresh();
$('close').addEventListener('click',()=>window.chrome.webview.postMessage('close'));
document.querySelector('header').addEventListener('mousedown',e=>{if(e.button===0&&!e.target.closest('#close'))window.chrome.webview.postMessage('drag')});
window.chrome.webview.postMessage('ready');
</script></body></html>
"""
