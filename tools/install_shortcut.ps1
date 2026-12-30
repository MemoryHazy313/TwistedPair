# Creates (or with -Remove deletes) the "TwistedPair" Start menu entry for
# the current user. It runs `twistedpair open` windowless: that focuses an
# open UI window, or opens the UI in Windows Terminal where it was last time.
param([switch]$Remove)

$root = Split-Path -Parent $PSScriptRoot
$lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'TwistedPair.lnk'

if ($Remove) {
    if (Test-Path $lnk) { Remove-Item -LiteralPath $lnk; "removed $lnk" } else { "no shortcut at $lnk" }
    return
}

$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath = Join-Path $root '.venv\Scripts\pythonw.exe'
$s.Arguments = '-m twistedpair open'
$s.WorkingDirectory = Join-Path $root 'app'        # python -m finds the package from here
$s.IconLocation = (Join-Path $root 'app\twistedpair\assets\icon.ico') + ',0'
$s.Description = 'TwistedPair: personal Spotify player'
$s.Save()
"created $lnk"
