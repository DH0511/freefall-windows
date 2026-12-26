"""Small Windows-only annotation layer for the in-process CLI.

The planner already emits draw commands.  The full app client paints them;
the CLI used by the self-build launcher had no client, so those commands
used to be accepted without being shown.  This module gives the CLI a
transparent, click-through, top-most WPF window and repaints it from a
small JSON scene file whenever the planner draws something.
"""

from __future__ import annotations

import atexit
import ctypes
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from .. import draw
from ..commands import Command

_PS = r"""
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class FreefallOverlayNative {
    [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int n);
    [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int n, int v);
    [DllImport("user32.dll")] public static extern bool SetWindowDisplayAffinity(IntPtr h, uint affinity);
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
}
"@
try { [void][FreefallOverlayNative]::SetProcessDpiAwarenessContext([IntPtr]::new(-4)) } catch {}
$xaml = @"
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        WindowStyle="None" AllowsTransparency="True" Background="Transparent"
        Topmost="True" ShowInTaskbar="False" ResizeMode="NoResize"
        WindowStartupLocation="Manual" Left="0" Top="0">
  <Canvas x:Name="Root" Background="Transparent"/>
</Window>
"@
$window = [System.Windows.Markup.XamlReader]::Load(
    (New-Object System.Xml.XmlNodeReader ([xml]$xaml)))
$window.Left = [System.Windows.SystemParameters]::VirtualScreenLeft
$window.Top = [System.Windows.SystemParameters]::VirtualScreenTop
$window.Width = [System.Windows.SystemParameters]::VirtualScreenWidth
$window.Height = [System.Windows.SystemParameters]::VirtualScreenHeight
$window.Add_SourceInitialized({
    $h = (New-Object System.Windows.Interop.WindowInteropHelper($window)).Handle
    $ex = [FreefallOverlayNative]::GetWindowLong($h, -20)
    # Layered + transparent to mouse + no activate: never steal focus.
    [void][FreefallOverlayNative]::SetWindowLong($h, -20, ($ex -bor 0x20 -bor 0x80000 -bor 0x08000000))
    # WDA_EXCLUDEFROMCAPTURE: annotations must never appear in our next frame.
    try { [void][FreefallOverlayNative]::SetWindowDisplayAffinity($h, 0x11) } catch {}
})
$root = $window.FindName("Root")
function Brush([string]$color) {
    if (-not $color) { return [System.Windows.Media.Brushes]::Red }
    try { return (New-Object System.Windows.Media.SolidColorBrush ([System.Windows.Media.ColorConverter]::ConvertFromString($color))) }
    catch { return [System.Windows.Media.Brushes]::Red }
}
function AddShape($s) {
    $W = $window.ActualWidth; if (-not $W) { $W = $window.Width }
    $H = $window.ActualHeight; if (-not $H) { $H = $window.Height }
    $X = $s.x * $W; $Y = $s.y * $H
    if ($s.kind -eq "rect" -or $s.kind -eq "ellipse") {
        $shape = if ($s.kind -eq "rect") { New-Object System.Windows.Shapes.Rectangle } else { New-Object System.Windows.Shapes.Ellipse }
        $shape.Width = [Math]::Max(1, $s.w * $W); $shape.Height = [Math]::Max(1, $s.h * $H)
        $shape.Stroke = (Brush $s.stroke); $shape.StrokeThickness = [double]$s.thickness
        if ($s.fill) { $shape.Fill = (Brush $s.fill) }
        [System.Windows.Controls.Canvas]::SetLeft($shape, $X)
        [System.Windows.Controls.Canvas]::SetTop($shape, $Y)
        $root.Children.Add($shape) | Out-Null
    } elseif ($s.kind -eq "line") {
        $shape = New-Object System.Windows.Shapes.Line
        $shape.X1=$s.x1*$W; $shape.Y1=$s.y1*$H; $shape.X2=$s.x2*$W; $shape.Y2=$s.y2*$H
        $shape.Stroke=(Brush $s.stroke); $shape.StrokeThickness=[double]$s.thickness
        $root.Children.Add($shape) | Out-Null
    } elseif ($s.kind -eq "text") {
        $border = New-Object System.Windows.Controls.Border
        $border.Background = (Brush $s.fill); $border.Padding = 4
        $tb = New-Object System.Windows.Controls.TextBlock
        $tb.Text = [string]$s.text; $tb.Foreground = (Brush $s.stroke)
        $tb.FontSize = [double]$s.size; $tb.TextWrapping = "Wrap"; $tb.MaxWidth = 900
        $border.Child = $tb
        [System.Windows.Controls.Canvas]::SetLeft($border, $X)
        [System.Windows.Controls.Canvas]::SetTop($border, $Y)
        $root.Children.Add($border) | Out-Null
    }
}
$state = @{ Pending = $null; Fading = $false }
function Set-Scene($doc) {
    $items = @($doc.shapes)
    if ($items.Count -eq 0) {
        if ($root.Children.Count -gt 0) {
            # A brief automatic fade-out instead of snapping the annotation
            # layer away.  (The window itself stays transparent and click-through.)
            $state.Fading = $true
            $fade = New-Object System.Windows.Media.Animation.DoubleAnimation
            $fade.From = 1.0; $fade.To = 0.0
            $fade.Duration = [System.Windows.Duration]([TimeSpan]::FromMilliseconds(180))
            $fade.Add_Completed({ if ($state.Fading) { $root.Children.Clear() } })
            $window.BeginAnimation([System.Windows.Window]::OpacityProperty, $fade)
        }
        return
    }
    # A new scene cancels any fade still in progress.
    $state.Fading = $false
    $window.BeginAnimation([System.Windows.Window]::OpacityProperty, $null)
    $window.Opacity = 1.0
    $root.Children.Clear()
    foreach ($s in $items) { AddShape $s }
}

# The parent writes one JSON line per change over stdin.  No polling, no disk
# reads, and an idle screen does no drawing at all.  ReadLineAsync is polled
# from the UI dispatcher because PowerShell script blocks cannot run on a
# foreign thread without their own runspace.
$reader = New-Object System.IO.StreamReader(
    [Console]::OpenStandardInput(), [Text.Encoding]::UTF8, $false)
$state.Pending = $reader.ReadLineAsync()
$timer = New-Object System.Windows.Threading.DispatcherTimer
$timer.Interval = [TimeSpan]::FromMilliseconds(25)
$timer.Add_Tick({
    $pending = $state.Pending
    if ($null -eq $pending -or -not $pending.IsCompleted) { return }
    try { $line = $pending.Result } catch { $line = $null }
    if ($null -eq $line) { $window.Close(); return }
    if ($line) {
        try { Set-Scene ($line | ConvertFrom-Json) } catch {}
    }
    $state.Pending = $reader.ReadLineAsync()
})
$timer.Start()
$window.Show()
[System.Windows.Threading.Dispatcher]::Run()
"""

_COLOR = {
    "red": "#E53935", "orange": "#FB8C00", "yellow": "#FDD835", "green": "#43A047",
    "mint": "#2DD4BF", "teal": "#00897B", "cyan": "#00ACC1", "blue": "#1E88E5",
    "indigo": "#3949AB", "purple": "#8E24AA", "pink": "#D81B60", "brown": "#6D4C41",
    "gray": "#757575", "white": "#FFFFFF", "black": "#111111",
}


def _color(value: Any, default: str = "red") -> str:
    if isinstance(value, str) and value.strip():
        return _COLOR.get(value.lower(), value if value.startswith("#") else _COLOR[default])
    return _COLOR[default]


class WindowsOverlay:
    """A tiny always-on-top annotation surface for Windows."""

    def __init__(self):
        if sys.platform != "win32":
            raise RuntimeError("WindowsOverlay is only for Windows")
        self._dir = Path.home() / ".freefall" / "annotations"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._script = self._dir / "overlay.ps1"
        self._scene = self._dir / "scene.json"
        self._script.write_text(_PS, encoding="utf-8")
        self._proc: subprocess.Popen | None = None
        self._shapes: list[dict[str, Any]] = []
        self._hud: list[dict[str, Any]] | None = None
        atexit.register(self.close)

    def _ensure(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
             "-File", str(self._script)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=flags,
        )

    def _write(self) -> None:
        p = self._proc
        if p is None or p.poll() is not None or p.stdin is None:
            return
        try:
            shapes = [*self._shapes, *(self._hud or [])]
            p.stdin.write(json.dumps({"shapes": shapes}, ensure_ascii=False) + "\n")
            p.stdin.flush()
        except (OSError, ValueError):
            pass

    def set_hud(self, phase: str, text: str = "") -> None:
        """Show a tiny click-through status capsule above the target app.

        The HUD is stored separately from annotations: a model ``clear`` can
        erase every teaching mark without erasing the listening/thinking
        status.  It uses only normalized coordinates because the WPF surface
        spans the virtual desktop.
        """
        labels = {
            "listening": "● 正在听",
            "thinking": "● 思考中",
            "acting": "⚡ 正在操作",
            "confirm": "⚠ 等待确认",
        }
        colors = {
            "listening": "#2DD4BF",
            "thinking": "#F0B85A",
            "acting": "#5AA7FF",
            "confirm": "#FF7D86",
            "reply": "#46D6A4",
        }
        phase = str(phase or "listening")
        if phase == "reply":
            summary = " ".join(str(text).split())[:48]
            label = f"💬 {summary}"
        else:
            label = labels.get(phase, str(text or phase))
        col = colors.get(phase, "#5AA7FF")
        self._hud = [
            {
                "kind": "rect",
                "id": "hud-bg",
                "x": 0.38,
                "y": 0.018,
                "w": 0.24,
                "h": 0.052,
                "stroke": "#40536A",
                "fill": "#E6111827",
                "thickness": 1,
            },
            {
                "kind": "text",
                "id": "hud-text",
                "x": 0.392,
                "y": 0.025,
                "text": label,
                "stroke": col,
                "fill": "#00000000",
                "size": 18,
            },
        ]
        self._ensure()
        self._write()

    def clear_hud(self) -> None:
        if self._hud is None:
            return
        self._hud = None
        self._write()

    def close(self) -> None:
        p, self._proc = self._proc, None
        if p is not None and p.poll() is None:
            try:
                if p.stdin is not None:
                    p.stdin.close()
                p.terminate()
                p.wait(timeout=1)
            except Exception:
                pass

    def _adapt_from_viewport(self, before_ids: set[int], frame: Any) -> None:
        """Restore coordinates drawn on an Auto-ROI crop back to full-frame fractions."""
        meta = getattr(frame, "meta", None)
        view = meta.get("viewport") if isinstance(meta, dict) else None
        if not isinstance(view, dict):
            return
        full_w = float(view.get("full_width") or 0)
        full_h = float(view.get("full_height") or 0)
        if full_w <= 0 or full_h <= 0:
            return
        ox = float(view.get("x") or 0)
        oy = float(view.get("y") or 0)
        vw = float(view.get("width") or getattr(frame, "width", full_w) or full_w)
        vh = float(view.get("height") or getattr(frame, "height", full_h) or full_h)
        for s in self._shapes:
            if id(s) in before_ids:
                continue
            for key in ("x", "x1", "x2"):
                if key in s:
                    s[key] = (ox + float(s[key]) * vw) / full_w
            for key in ("y", "y1", "y2"):
                if key in s:
                    s[key] = (oy + float(s[key]) * vh) / full_h
            if "w" in s:
                s["w"] = float(s["w"]) * vw / full_w
            if "h" in s:
                s["h"] = float(s["h"]) * vh / full_h

    def _adapt_to_virtual(self, before_ids: set[int], display: Any) -> None:
        """Turn frame fractions into fractions of the virtual desktop.

        The overlay spans every display (WPF's VirtualScreen* rectangle) and
        starts at its top-left.  Shapes were recorded as fractions of just the
        captured display's frame; shift them by its global origin, then
        normalise against the virtual desktop.  A frame without display
        metadata keeps the old, single-screen fractions (also used by tests).
        """
        if display is None or sys.platform != "win32":
            return
        u = ctypes.windll.user32
        vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
        if vw <= 0 or vh <= 0:
            return
        sw, sh = float(display.width_pt), float(display.height_pt)
        for s in self._shapes:
            if id(s) in before_ids:
                continue
            for key in ("x", "x1", "x2"):
                if key in s:
                    s[key] = (float(display.x) + float(s[key]) * sw - vx) / vw
            for key in ("y", "y1", "y2"):
                if key in s:
                    s[key] = (float(display.y) + float(s[key]) * sh - vy) / vh
            if "w" in s:
                s["w"] = float(s["w"]) * sw / vw
            if "h" in s:
                s["h"] = float(s["h"]) * sh / vh

    def _erase_bounds(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        fw: float,
        fh: float,
        display: Any,
        viewport: dict[str, Any] | None = None,
    ) -> tuple[float, float, float, float]:
        if isinstance(viewport, dict):
            full_w = float(viewport.get("full_width") or 0)
            full_h = float(viewport.get("full_height") or 0)
            if full_w > 0 and full_h > 0:
                x = float(viewport.get("x") or 0) + x
                y = float(viewport.get("y") or 0) + y
                fw, fh = full_w, full_h
        rx, ry, rw, rh = x / fw, y / fh, w / fw, h / fh
        if display is not None and sys.platform == "win32":
            u = ctypes.windll.user32
            vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
            vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
            if vw > 0 and vh > 0:
                sw, sh = float(display.width_pt), float(display.height_pt)
                rx = (float(display.x) + rx * sw - vx) / vw
                ry = (float(display.y) + ry * sh - vy) / vh
                rw = rw * sw / vw
                rh = rh * sh / vh
        return rx, ry, rx + rw, ry + rh

    # Plan commands use screenshot pixels.  The WPF canvas is in logical
    # screen DIP; divide by frame size and multiply by canvas size in PS via
    # the scaling fields below (baked here because the canvas fills primary).
    def _add(self, prim: dict[str, Any]) -> None:
        self._shapes.append(prim)
        if len(self._shapes) > 160:
            self._shapes = self._shapes[-160:]

    def draw(self, cmd: Command, frame: Any) -> str | None:
        before_ids = set(map(id, self._shapes))
        verb = cmd.verb[3:] if cmd.verb.startswith("el_") else cmd.verb
        a = cmd.args
        fw = float(getattr(frame, "width", 1280) or 1280)
        fh = float(getattr(frame, "height", 800) or 800)
        if verb == "clear":
            self._shapes.clear(); self._ensure(); self._write(); return None
        if verb == "erase":
            if "id" in a:
                self._shapes = [s for s in self._shapes if s.get("id") != a["id"]]
            else:
                x, y, w, h = (float(a.get(k, 0)) for k in ("x", "y", "w", "h"))
                meta = getattr(frame, "meta", None)
                view = meta.get("viewport") if isinstance(meta, dict) else None
                ex0, ey0, ex1, ey1 = self._erase_bounds(
                    x, y, w, h, fw, fh, getattr(frame, "display", None), view
                )
                self._shapes = [s for s in self._shapes if not (
                    ex0 <= float(s.get("x", s.get("x1", -1e9))) <= ex1 and
                    ey0 <= float(s.get("y", s.get("y1", -1e9))) <= ey1)]
            self._ensure(); self._write(); return None
        if "el" in a:
            # The CLI supplies a fresh foreground UI Automation table each
            # turn.  Turn the element's rectangle into the same geometry the
            # planner would have written for plain coordinates.
            el = a.get("element")
            if not isinstance(el, dict):
                return "the element mark has no rectangle"
            try:
                ex, ey, ew, eh = (float(el[k]) for k in ("x", "y", "w", "h"))
            except (KeyError, TypeError, ValueError):
                return "the element mark has no rectangle"
            cx, cy = ex + ew / 2, ey + eh / 2
            if verb in ("box", "highlight", "ellipse"):
                a = {**a, "x": ex, "y": ey, "w": max(1.0, ew), "h": max(1.0, eh)}
            elif verb == "circle":
                a = {**a, "x": cx, "y": cy, "r": max(ew, eh) / 2}
            elif verb == "arrow":
                a = {**a, "x1": cx, "y1": ey - 36.0, "x2": cx, "y2": cy}
            elif verb == "step":
                # A step is a number badge tucked into the element's corner:
                # centred labels hide the control text itself and overlap the
                # neighbouring keys.
                a = {**a, "x": ex + 2.0, "y": ey + 2.0}
            else:
                a = {**a, "x": cx, "y": cy}
        w = float(a.get("width", 4))
        col = _color(a.get("color"), "red")
        # WPF canvas is primary-screen logical pixels; the first tick has no
        # ActualWidth on the server side, so send fractions in [0,1] and let
        # the script multiply by PrimaryScreenWidth/Height.
        sx = fw
        sy = fh
        if verb in ("point", "point_at"):
            px, py = float(a["x"]), float(a["y"])
            radius = 16.0
            self._add({"kind": "ellipse", "x": (px - radius) / sx, "y": (py - radius) / sy,
                       "w": 2 * radius / sx, "h": 2 * radius / sy,
                       "stroke": col, "fill": "", "thickness": max(3.0, w)})
            self._add({"kind": "line", "x1": (px - 22) / sx, "y1": py / sy,
                       "x2": (px + 22) / sx, "y2": py / sy, "stroke": col, "thickness": 2})
            if a.get("label"):
                self._add({"kind": "text", "x": max(0.0, (px + 20) / sx), "y": max(0.0, (py - 30) / sy),
                           "text": a["label"], "stroke": "#FFFFFF", "fill": col, "size": 22})
        elif verb in ("box", "highlight"):
            x, y, bw, bh = a["x"], a["y"], a["w"], a["h"]
            self._add({"kind": "rect", "id": a.get("id"), "x": x/sx, "y": y/sy, "w": bw/sx, "h": bh/sy,
                       "stroke": col, "fill": "#33E53935" if verb == "highlight" else "",
                       "thickness": w, "label": a.get("label", "")})
            if a.get("label"):
                self._add({"kind": "text", "x": x/sx, "y": max(0, (y-30)/sy), "text": a["label"],
                           "stroke": "#FFFFFF", "fill": col, "size": 22})
        elif verb == "circle":
            r = a["r"]
            self._add({"kind": "ellipse", "id": a.get("id"), "x": (a["x"]-r)/sx, "y": (a["y"]-r)/sy,
                       "w": 2*r/sx, "h": 2*r/sy, "stroke": col, "fill": "", "thickness": w})
        elif verb == "ellipse":
            self._add({"kind": "ellipse", "id": a.get("id"), "x": a["x"]/sx, "y": a["y"]/sy,
                       "w": a["w"]/sx, "h": a["h"]/sy, "stroke": col, "fill": "", "thickness": w})
        elif verb in ("line", "arrow"):
            self._add({"kind": "line", "id": a.get("id"), "x1": a["x1"]/sx, "y1": a["y1"]/sy,
                       "x2": a["x2"]/sx, "y2": a["y2"]/sy, "stroke": col, "thickness": w})
            if verb == "arrow" and a.get("label"):
                self._add({"kind": "text", "x": max(0.0, min(.9, a["x2"]/sx + 0.008)),
                           "y": max(0.0, min(.92, a["y2"]/sy + 0.008)),
                           "text": a["label"], "stroke": "#FFFFFF", "fill": col, "size": 22})
        elif verb in ("stroke",):
            pts = a.get("pts", [])
            for p, q in zip(pts, pts[1:]):
                self._add({"kind": "line", "x1": p[0]/sx, "y1": p[1]/sy, "x2": q[0]/sx,
                           "y2": q[1]/sy, "stroke": col, "thickness": w})
        elif verb in ("label", "text", "card", "answer", "step", "say"):
            x = a.get("x", 20); y = a.get("y", 20)
            txt = a.get("text") or a.get("label") or ""
            compact_step = verb == "step" and "el" in a
            if verb == "step":
                txt = str(a.get("n", "")).strip() if compact_step else f"{a.get('n', '')}  {a.get('label', '')}".strip()
            if not txt:
                return None
            self._add({"kind": "text", "id": a.get("id"), "x": max(0, min(.9, x/sx)),
                       "y": max(0, min(.92, y/sy)), "text": txt, "stroke": "#FFFFFF",
                       "fill": col if verb not in ("text",) else "#DD111111",
                       "size": 16 if compact_step else (24 if verb != "card" else 20)})
        elif verb in ("pen", "marker"):
            x, y = a.get("x", 0), a.get("y", 0)
            for dx, dy in a.get("moves", []):
                nx, ny = x+dx, y+dy
                self._add({"kind": "line", "x1": x/sx, "y1": y/sy, "x2": nx/sx, "y2": ny/sy,
                           "stroke": col, "thickness": max(2, w if verb == "pen" else w+6)})
                x, y = nx, ny
        else:
            return None
        self._adapt_from_viewport(before_ids, frame)
        self._adapt_to_virtual(before_ids, getattr(frame, "display", None))
        self._ensure(); self._write(); return None
