param(
    [Parameter(Mandatory=$true)][string]$Url,
    [int]$Width = 1040,
    [int]$Height = 840,
    [string]$IconPath = ''
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PATH = $here + ';' + $env:PATH
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class DesktopNative {
    [DllImport("dwmapi.dll")]
    public static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);
}
"@

$coreAssembly = Join-Path $here 'Microsoft.Web.WebView2.Core.dll'
$formsAssembly = Join-Path $here 'Microsoft.Web.WebView2.WinForms.dll'
[void][System.Reflection.Assembly]::Load([System.IO.File]::ReadAllBytes($coreAssembly))
[void][System.Reflection.Assembly]::Load([System.IO.File]::ReadAllBytes($formsAssembly))
[void][System.Windows.Forms.Application]::EnableVisualStyles()

$dataDir = Join-Path $env:LOCALAPPDATA 'Freefall'
if (-not (Test-Path -LiteralPath $dataDir)) {
    New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
}
$stateFile = Join-Path $dataDir 'desktop_window.json'
$script:allowExit = $false
$script:docked = $false
$script:closePref = ''
$script:restoreBounds = $null

function Read-WindowState {
    if (-not (Test-Path -LiteralPath $stateFile)) { return $null }
    try {
        return Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        return $null
    }
}

function Save-WindowState([System.Windows.Forms.Form]$f) {
    try {
        $b = if ($f.WindowState -eq [System.Windows.Forms.FormWindowState]::Normal) { $f.Bounds } else { $f.RestoreBounds }
        $rb = if ($null -ne $script:restoreBounds) { $script:restoreBounds } else { $b }
        $obj = [ordered]@{
            x = [int]$b.X
            y = [int]$b.Y
            width = [int]$b.Width
            height = [int]$b.Height
            docked = [bool]$script:docked
            close_action = [string]$script:closePref
            restore_x = [int]$rb.X
            restore_y = [int]$rb.Y
            restore_w = [int]$rb.Width
            restore_h = [int]$rb.Height
        }
        $json = $obj | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($stateFile, $json, [System.Text.Encoding]::UTF8)
    } catch {}
}

function Test-BoundsVisible([int]$x, [int]$y, [int]$w, [int]$h) {
    if ($w -lt 360 -or $h -lt 480) { return $false }
    $rect = New-Object System.Drawing.Rectangle($x, $y, $w, $h)
    foreach ($scr in [System.Windows.Forms.Screen]::AllScreens) {
        $inter = [System.Drawing.Rectangle]::Intersect($scr.WorkingArea, $rect)
        if ($inter.Width -ge 120 -and $inter.Height -ge 120) { return $true }
    }
    return $false
}

$form = New-Object System.Windows.Forms.Form
$form.Text = 'Freefall 桌面'
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
$form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Dpi
$form.MinimumSize = New-Object System.Drawing.Size(400, 560)
$form.BackColor = [System.Drawing.Color]::FromArgb(11, 16, 24)

$candidateIcons = @()
if ($IconPath) { $candidateIcons += $IconPath }
$candidateIcons += (Join-Path $here '..\..\..\..\freefall.ico')
$candidateIcons += (Join-Path $here '..\..\..\..\..\clients\windows\packaging\freefall.ico')
foreach ($ico in $candidateIcons) {
    try {
        if ($ico -and (Test-Path -LiteralPath $ico)) {
            $form.Icon = New-Object System.Drawing.Icon((Resolve-Path -LiteralPath $ico).Path)
            break
        }
    } catch {}
}

$area = [System.Windows.Forms.Screen]::FromPoint([System.Windows.Forms.Cursor]::Position).WorkingArea
$saved = Read-WindowState
if ($null -ne $saved) {
    if ($saved.PSObject.Properties['close_action']) {
        $script:closePref = [string]$saved.close_action
    }
    if ($saved.PSObject.Properties['docked']) {
        $script:docked = [bool]$saved.docked
    }
    if ($saved.PSObject.Properties['restore_w'] -and [int]$saved.restore_w -ge 400) {
        $script:restoreBounds = New-Object System.Drawing.Rectangle(
            [int]$saved.restore_x, [int]$saved.restore_y, [int]$saved.restore_w, [int]$saved.restore_h
        )
    }
}
if ($null -ne $saved -and (Test-BoundsVisible ([int]$saved.x) ([int]$saved.y) ([int]$saved.width) ([int]$saved.height))) {
    $form.Bounds = New-Object System.Drawing.Rectangle([int]$saved.x, [int]$saved.y, [int]$saved.width, [int]$saved.height)
} else {
    $w = [Math]::Min($Width, [Math]::Max(460, $area.Width - 60))
    $h = [Math]::Min($Height, [Math]::Max(580, $area.Height - 60))
    $x = $area.Left + [int](($area.Width - $w) / 2)
    $y = $area.Top + [int](($area.Height - $h) / 2)
    $form.Bounds = New-Object System.Drawing.Rectangle($x, $y, $w, $h)
}

function Set-DarkTitleBar([IntPtr]$hwnd) {
    $dark = 1
    try { [void][DesktopNative]::DwmSetWindowAttribute($hwnd, 20, [ref]$dark, 4) } catch {}
    try { [void][DesktopNative]::DwmSetWindowAttribute($hwnd, 19, [ref]$dark, 4) } catch {}
}

function Toggle-DockMode {
    $scr = [System.Windows.Forms.Screen]::FromControl($form).WorkingArea
    if (-not $script:docked) {
        if ($form.WindowState -eq [System.Windows.Forms.FormWindowState]::Normal) {
            $script:restoreBounds = $form.Bounds
        }
        $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
        $dw = [Math]::Min(440, $scr.Width - 20)
        $dh = [Math]::Max(560, $scr.Height - 24)
        $dx = $scr.Right - $dw - 10
        $dy = $scr.Top + 12
        $form.Bounds = New-Object System.Drawing.Rectangle($dx, $dy, $dw, $dh)
        $script:docked = $true
    } else {
        $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
        if ($null -ne $script:restoreBounds -and (Test-BoundsVisible $script:restoreBounds.X $script:restoreBounds.Y $script:restoreBounds.Width $script:restoreBounds.Height)) {
            $form.Bounds = $script:restoreBounds
        } else {
            $rw = [Math]::Min(1040, $scr.Width - 80)
            $rh = [Math]::Min(840, $scr.Height - 80)
            $rx = $scr.Left + [int](($scr.Width - $rw) / 2)
            $ry = $scr.Top + [int](($scr.Height - $rh) / 2)
            $form.Bounds = New-Object System.Drawing.Rectangle($rx, $ry, $rw, $rh)
        }
        $script:docked = $false
    }
    Save-WindowState $form
    try {
        if ($null -ne $wv.CoreWebView2) {
            $payload = (@{ op = 'dock_state'; docked = $script:docked } | ConvertTo-Json -Compress)
            $wv.CoreWebView2.PostWebMessageAsJson($payload)
        }
    } catch {}
}

$wv = New-Object Microsoft.Web.WebView2.WinForms.WebView2
$wv.Dock = [System.Windows.Forms.DockStyle]::Fill
$wv.DefaultBackgroundColor = [System.Drawing.Color]::FromArgb(11, 16, 24)
$wv.CreationProperties = New-Object Microsoft.Web.WebView2.WinForms.CoreWebView2CreationProperties
$wv.CreationProperties.UserDataFolder = Join-Path $dataDir 'DesktopWebView'
$form.Controls.Add($wv)
$script:webReady = $false

$wv.add_CoreWebView2InitializationCompleted({
    param($sender, $eventArgs)
    if (-not $eventArgs.IsSuccess) {
        $ex = $eventArgs.InitializationException
        $detail = if ($null -ne $ex) { $ex.ToString() } else { 'unknown error' }
        [Console]::Error.WriteLine('Desktop WebView2 initialization failed: ' + $detail)
        $script:allowExit = $true
        [Environment]::ExitCode = 72
        $form.Close()
        return
    }
    $s = $sender.CoreWebView2.Settings
    $s.IsStatusBarEnabled = $false
    $s.AreDefaultContextMenusEnabled = $true
    $s.AreDevToolsEnabled = $false
    $sender.CoreWebView2.add_PermissionRequested({
        param($psender, $pe)
        if ($pe.Uri -like 'http://127.0.0.1:*') {
            $pe.State = [Microsoft.Web.WebView2.Core.CoreWebView2PermissionState]::Allow
        }
    })
    $sender.CoreWebView2.add_WebMessageReceived({
        param($wsender, $e)
        $raw = $e.WebMessageAsJson
        $cmd = $null
        try { $cmd = $raw | ConvertFrom-Json } catch {}
        $op = if ($cmd -is [string]) { $cmd } elseif ($null -ne $cmd -and $cmd.PSObject.Properties['op']) { [string]$cmd.op } else { '' }
        if ($null -ne $cmd -and $cmd -isnot [string] -and $cmd.PSObject.Properties['remember'] -and [bool]$cmd.remember) {
            if ($op -eq 'hide_to_tray') { $script:closePref = 'tray' }
            elseif ($op -eq 'exit_app') { $script:closePref = 'exit' }
        }
        switch ($op) {
            'ready' {
                $script:webReady = $true
                try {
                    $payload = (@{ op = 'host_ready'; docked = $script:docked; close_action = $script:closePref } | ConvertTo-Json -Compress)
                    $wsender.PostWebMessageAsJson($payload)
                } catch {}
            }
            'hide_to_tray' {
                Save-WindowState $form
                $form.Hide()
            }
            'exit_app' {
                Save-WindowState $form
                $script:allowExit = $true
                $form.Close()
            }
            'dock_toggle' {
                Toggle-DockMode
            }
            'reset_close_pref' {
                $script:closePref = ''
                Save-WindowState $form
            }
        }
    })
    $sender.CoreWebView2.Navigate($Url)
})

$form.add_HandleCreated({
    Set-DarkTitleBar $form.Handle
})
$form.add_Resize({
    if ($form.WindowState -eq [System.Windows.Forms.FormWindowState]::Minimized) {
        $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
        Save-WindowState $form
        $form.Hide()
    }
})
$form.add_FormClosing({
    param($sender, $e)
    if ($script:allowExit -or $e.CloseReason -ne [System.Windows.Forms.CloseReason]::UserClosing) {
        Save-WindowState $form
        return
    }
    if ($script:closePref -eq 'tray') {
        $e.Cancel = $true
        Save-WindowState $form
        $form.Hide()
        return
    }
    if ($script:closePref -eq 'exit') {
        Save-WindowState $form
        return
    }
    if ($script:webReady -and $null -ne $wv.CoreWebView2) {
        $e.Cancel = $true
        try {
            [void]$wv.CoreWebView2.ExecuteScriptAsync('window.__ffAskClose && window.__ffAskClose()')
            return
        } catch {}
    }
    $ans = [System.Windows.Forms.MessageBox]::Show(
        "点击「是」最小化到系统托盘（Ctrl+Shift+Space 随时呼出）；`n点击「否」彻底退出 Freefall 桌面。",
        '关闭 Freefall 桌面',
        [System.Windows.Forms.MessageBoxButtons]::YesNoCancel,
        [System.Windows.Forms.MessageBoxIcon]::Question
    )
    if ($ans -eq [System.Windows.Forms.DialogResult]::Yes) {
        $e.Cancel = $true
        Save-WindowState $form
        $form.Hide()
    } elseif ($ans -eq [System.Windows.Forms.DialogResult]::Cancel) {
        $e.Cancel = $true
    } else {
        Save-WindowState $form
    }
})
$form.add_Shown({
    Set-DarkTitleBar $form.Handle
    try { $task = $wv.EnsureCoreWebView2Async() }
    catch {
        [Console]::Error.WriteLine($_.Exception.ToString())
        $script:allowExit = $true
        [Environment]::ExitCode = 72
        $form.Close()
    }
})

[void]$form.ShowDialog()
$form.Dispose()
