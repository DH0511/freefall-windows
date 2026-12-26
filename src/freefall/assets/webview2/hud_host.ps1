param(
    [Parameter(Mandatory=$true)][string]$Url,
    [int]$Width = 420,
    [int]$Height = 124
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
# DllImport for WebView2Loader.dll searches PATH, not necessarily the script
# directory (the HUD launches with CREATE_NO_WINDOW and cwd can be reset).
$env:PATH = $here + ';' + $env:PATH
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HudNative {
    [DllImport("user32.dll")]
    public static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);
    [DllImport("user32.dll")]
    public static extern bool ReleaseCapture();
    [DllImport("user32.dll")]
    public static extern IntPtr SendMessage(IntPtr hWnd, int Msg, int wParam, int lParam);
}
"@
# Load bytes so the SDK DLLs work when they came from a downloaded NuGet
# archive (which can carry a Mark-of-the-Web attachment stream).
$coreAssembly = Join-Path $here 'Microsoft.Web.WebView2.Core.dll'
$formsAssembly = Join-Path $here 'Microsoft.Web.WebView2.WinForms.dll'
[void][System.Reflection.Assembly]::Load([System.IO.File]::ReadAllBytes($coreAssembly))
[void][System.Reflection.Assembly]::Load([System.IO.File]::ReadAllBytes($formsAssembly))
[void][System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.Text = 'Freefall HUD'
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
$form.ShowInTaskbar = $false
$form.TopMost = $true
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
$form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Dpi
$form.Size = New-Object System.Drawing.Size($Width, $Height)
$area = [System.Windows.Forms.Screen]::FromPoint([System.Windows.Forms.Cursor]::Position).WorkingArea
$form.Location = New-Object System.Drawing.Point(($area.Right - $Width - 20), ($area.Bottom - $Height - 20))
$form.BackColor = [System.Drawing.Color]::FromArgb(11, 20, 34)

$wv = New-Object Microsoft.Web.WebView2.WinForms.WebView2
$wv.Dock = [System.Windows.Forms.DockStyle]::Fill
$wv.DefaultBackgroundColor = [System.Drawing.Color]::FromArgb(11, 20, 34)
$wv.CreationProperties = New-Object Microsoft.Web.WebView2.WinForms.CoreWebView2CreationProperties
$wv.CreationProperties.UserDataFolder = Join-Path $env:LOCALAPPDATA 'Freefall\HudWebView'
$form.Controls.Add($wv)

$wv.add_CoreWebView2InitializationCompleted({
    param($sender, $eventArgs)
    if (-not $eventArgs.IsSuccess) {
        $ex = $eventArgs.InitializationException
        $detail = 'null'
        if ($null -ne $ex) {
            $detail = $ex.GetType().FullName + ': ' + $ex.Message + ' | ' + $ex.StackTrace
            if ($null -ne $ex.InnerException) { $detail += ' | INNER ' + $ex.InnerException.ToString() }
        }
        [Console]::Error.WriteLine('WebView2 initialization failed: ' + $detail)
        $form.Close()
        return
    }
    $s = $sender.CoreWebView2.Settings
    $s.AreDefaultContextMenusEnabled = $false
    $s.AreDevToolsEnabled = $false
    $s.IsStatusBarEnabled = $false
    $s.IsZoomControlEnabled = $false
    $s.AreBrowserAcceleratorKeysEnabled = $false
    $sender.CoreWebView2.add_WebMessageReceived({
        param($wsender, $e)
        $msg = $e.WebMessageAsJson
        if ($msg -match 'close') { $form.Close() }
        elseif ($msg -match 'drag') {
            [void][HudNative]::ReleaseCapture()
            [void][HudNative]::SendMessage($form.Handle, 0xA1, 2, 0)
        }
    })
    $sender.CoreWebView2.Navigate($Url)
})
$form.add_HandleCreated({
    # WDA_EXCLUDEFROMCAPTURE (0x11): keep the floating HUD out of screenshots
    # and Live WebRTC video frames so Freefall never photographs itself.
    try { [void][HudNative]::SetWindowDisplayAffinity($form.Handle, 0x11) } catch {}
})
$form.add_Shown({
    try { [void][HudNative]::SetWindowDisplayAffinity($form.Handle, 0x11) } catch {}
    try { $task = $wv.EnsureCoreWebView2Async() }
    catch {
        [Console]::Error.WriteLine($_.Exception.ToString())
        $form.Close()
    }
})
[void]$form.ShowDialog()
$form.Dispose()
