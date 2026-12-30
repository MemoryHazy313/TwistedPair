# Captures one window to a PNG so its rendering can be inspected.
# Only the window itself is captured (PrintWindow), even when covered by
# others; nothing else on the screen. Matches terminal windows only.
#   tools\snap.ps1 [-Title TwistedPair] [-Hwnd <window handle>] [-Out path.png]
# With -Hwnd, exactly that window is captured (the title lookup below only
# sees each Windows Terminal process's main window, which may be another one).
param([string]$Title = 'TwistedPair', [long]$Hwnd = 0, [string]$Out = (Join-Path $env:TEMP 'twistedpair-snap.png'))

Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class SnapNative {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
}
'@

if ($Hwnd -ne 0) {
    $h = [IntPtr]$Hwnd
    $label = "window $Hwnd"
} else {
    $terminals = 'WindowsTerminal', 'OpenConsole', 'conhost'
    $p = Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $terminals -contains $_.ProcessName -and
                                      $_.MainWindowTitle -like "*$Title*" } | Select-Object -First 1
    if (-not $p) { throw "no terminal window with '$Title' in its title (is the app's tab the active one?)" }
    $h = $p.MainWindowHandle
    $label = "'$($p.MainWindowTitle)'"
}
if ([SnapNative]::IsIconic($h)) { throw "the window is minimized; restore it first" }

$r = New-Object SnapNative+RECT
[SnapNative]::GetWindowRect($h, [ref]$r) | Out-Null
$bmp = New-Object System.Drawing.Bitmap ($r.R - $r.L), ($r.B - $r.T)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
[SnapNative]::PrintWindow($h, $hdc, 2) | Out-Null    # 2 = PW_RENDERFULLCONTENT
$g.ReleaseHdc($hdc)
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
"captured $label ($($r.R - $r.L)x$($r.B - $r.T)) to $Out"
