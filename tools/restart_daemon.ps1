# Restarts the TwistedPair daemon cleanly and windowless, keeping playback.
# Only the daemon that was running when this started is stopped (or, if it
# will not exit, killed). If something else starts a daemon in the meantime
# (an open UI does that when it finds none), that one is kept, not fought.
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
$pyw = Join-Path $root '.venv\Scripts\pythonw.exe'
$env:PYTHONPATH = Join-Path $root 'app'
Remove-Item Env:\NO_COLOR -ErrorAction SilentlyContinue   # never pass it to the daemon (it reaches tray-opened UIs)

function Get-DaemonPids {
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -like '*twistedpair daemon*' } | ForEach-Object { $_.ProcessId })
}
function Test-Ready { (& $py -m twistedpair status 2>$null) -match 'player ready: True' }

$status = & $py -m twistedpair status 2>$null
# only music that was playing here is taken back: a transfer starts playback, so
# a paused song resumed by itself after a restart (2026-11-25)
$wasPlaying = ($status -match '^playing: ') -and -not ($status -match 'not the active device')
$old = Get-DaemonPids
& $py -m twistedpair stop --restart 2>$null | Out-Null     # --restart: the open app window stays
# it ends a playlist change under way first: up to 40 s, usually at once
for ($i = 0; $i -lt 90; $i++) {
    if (-not (Get-DaemonPids | Where-Object { $old -contains $_ })) { break }
    Start-Sleep -Milliseconds 500
}
$stuck = @(Get-DaemonPids | Where-Object { $old -contains $_ })
if ($stuck.Count) {
    "old daemon did not exit; stopping pids $($stuck -join ', ')"
    $stuck | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

if (Get-DaemonPids) {
    "a daemon was started by something else meanwhile (an open UI); keeping it"
} else {
    if (Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue) { throw "port 5173 still in use" }
    Start-Process -FilePath $pyw -ArgumentList '-m', 'twistedpair', 'daemon' -WorkingDirectory (Join-Path $root 'app')
}
$ready = $false
for ($i = 0; $i -lt 40 -and -not $ready; $i++) { Start-Sleep -Milliseconds 500; $ready = Test-Ready }
"daemon ready: $([bool]$ready)"
if ($ready -and $wasPlaying) { & $py -m twistedpair transfer; Start-Sleep -Seconds 3 }
& $py -m twistedpair status | Select-Object -First 3
