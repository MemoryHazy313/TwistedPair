# One-step setup of TwistedPair on this PC. Safe to run again: it repairs,
# never deletes your data (%APPDATA%\TwistedPair stays as it is). It asks
# before installing anything (-Yes answers yes to those questions).
#   1. finds Python 3.12, or installs it when you say so (winget, else
#      python.org's installer, hash- and signature-checked; per user, no admin)
#   2. creates the virtual environment .venv (if missing)
#   3. installs the locked dependencies: exact versions, each file checked
#      against its sha256 hash, wheels only (no build scripts run); the
#      video panel's extras too when app\requirements-video.lock is there
#      (skip them with -NoVideo) and quickjs-ng's qjs.exe for them (the
#      official file, hash-checked; the app runs it at Low integrity)
#   4. creates the Start menu entry; asks whether the background player
#      should start with Windows (off unless you say so, or -StartWithWindows;
#      the tray menu switches it later)
#   5. checks for Brave or Chrome (the hidden audio player needs one; it uses
#      a profile of its own, so your own browsing is untouched), or installs
#      Brave when you say so (Brave's silent installer, hash- and
#      signature-checked, else winget)
#   6. opens TwistedPair (skip with -NoOpen); the first start walks you
#      through Spotify's developer app and the login
# Run it with setup.cmd in the project folder (a double click is enough).
param([switch]$NoOpen, [switch]$NoVideo, [switch]$Yes, [switch]$StartWithWindows)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$app = Join-Path $root 'app'
Remove-Item Env:\NO_COLOR -ErrorAction SilentlyContinue      # never pass it on to the app

"TwistedPair setup in $root"
"(do not click inside this window: a click pauses it until Esc is pressed)"

function Ask {
    # A yes/no question; Enter takes the default. Without a console to answer
    # in (input redirected), the default.
    param([string]$Question, [bool]$Default)
    if ([Console]::IsInputRedirected) { return $Default }
    $answer = Read-Host "  $Question $(if ($Default) { '[Y/n]' } else { '[y/N]' })"
    if (-not $answer) { return $Default }
    return $answer -match '^\s*(y|yes)\s*$'
}

# 1. Python 3.12 (the locked wheels are built for it); installed when missing and you say so
function Find-Python {
    try { $v = (& py -3.12 -c "import sys; print(sys.version.split()[0])" 2>$null); if ($v) { return @('py', '-3.12', $v) } } catch { }
    $exe = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
    if (Test-Path $exe) {
        try { $v = (& $exe -c "import sys; print(sys.version.split()[0])" 2>$null); if ($v) { return @($exe, $null, $v) } } catch { }
    }
    return $null
}
. (Join-Path $PSScriptRoot 'installers.ps1')
$python = Find-Python
if (-not $python) {
    if (-not ($Yes -or (Ask "Python 3.12 is not installed. Install it now, for this user only (python.org's installer)?" $true))) {
        throw "TwistedPair needs Python 3.12. Install it from python.org, or run setup again and answer yes."
    }
    "  installing Python 3.12 (this takes a minute)"
    Install-Python312
    $python = Find-Python
    if (-not $python) { throw "Python 3.12 did not install. Install it from python.org, then run setup again." }
}
$pyExe, $pyArg, $version = $python
"  Python $version"

# 2. virtual environment
$venvPy = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    "  creating .venv"
    if ($pyArg) { & $pyExe $pyArg -m venv (Join-Path $root '.venv') } else { & $pyExe -m venv (Join-Path $root '.venv') }
    if ($LASTEXITCODE) { throw "could not create .venv" }
}

# 3. locked dependencies
"  installing the locked dependencies (hash-checked)"
& $venvPy -m pip install --disable-pip-version-check --quiet --require-hashes --only-binary=:all: --no-deps `
    -r (Join-Path $app 'requirements.lock')
if ($LASTEXITCODE) { throw "installing the dependencies failed; nothing else was changed" }
$videoLock = Join-Path $app 'requirements-video.lock'
if (-not $NoVideo -and (Test-Path $videoLock)) {
    "  installing the video panel's extras (hash-checked)"
    & $venvPy -m pip install --disable-pip-version-check --quiet --require-hashes --only-binary=:all: --no-deps -r $videoLock
    if ($LASTEXITCODE) {
        "  WARNING: the video extras did not install; the app runs without the video panel"
    } else {
        try {
            Install-Qjs -Path (Join-Path $app 'twistedpair\video\qjs.exe')
            "  quickjs for the video panel: the official file, checked (the app runs it at Low integrity)"
        } catch {
            "  WARNING: quickjs could not be set up ($_); YouTube videos then need deno or node installed"
        }
    }
}

# 4. shortcuts: the Start menu entry; the Startup entry only when you say so
& (Join-Path $PSScriptRoot 'install_shortcut.ps1') | ForEach-Object { "  $_" }
$env:PYTHONPATH = $app
$autostartOn = (& $venvPy -c "from twistedpair import autostart; print(int(autostart.sync()))") -eq '1'
if ($autostartOn) {
    "  start with Windows: on (the tray menu switches it off)"
} elseif ($StartWithWindows -or (Ask "Start the background player when you log in to Windows? (the tray menu changes it later)" $false)) {
    & $venvPy -c "from twistedpair import autostart, config; autostart.set_enabled(True); config.update(start_with_windows=True)"
    if ($LASTEXITCODE) { throw "could not set up starting with Windows" }
    "  start with Windows: on"
} else {
    "  start with Windows: off (the tray menu switches it on)"
}

# 5. the browser for the hidden audio player; Brave installed when there is none and you say so
$browser = & $venvPy -c @"
from twistedpair import config
from twistedpair.shell import find_browser
try:
    print(find_browser(config.load().get('browser', '')))
except FileNotFoundError:
    print('')
"@
if ($browser) {
    "  audio player browser: $browser (with a profile of its own)"
} elseif ($Yes -or (Ask "The hidden audio player needs Brave or Chrome, and neither is installed. Install Brave now, for this user only?" $true)) {
    "  installing Brave"
    Install-Brave
    $browser = & $venvPy -c @"
from twistedpair import config
from twistedpair.shell import find_browser
try:
    print(find_browser(config.load().get('browser', '')))
except FileNotFoundError:
    print('')
"@
    if ($browser) { "  audio player browser: $browser" } else { "  WARNING: Brave did not install. Install Brave from brave.com, then open TwistedPair." }
} else {
    "  WARNING: no Brave or Chrome; install one, then open TwistedPair."
}

# 6. open it
if (-not $NoOpen) {
    Start-Process (Join-Path $root '.venv\Scripts\pythonw.exe') -ArgumentList '-m', 'twistedpair', 'open' -WorkingDirectory $app
    "Done: TwistedPair is opening."
} else {
    "Done. Open TwistedPair from the Start menu."
}
