# Helpers for setup.ps1: get Python 3.12, Brave and quickjs (the video panel's
# JavaScript runtime) onto a PC that has none of them. Setup asks before any
# of these is installed. winget when it is there (it checks its own hashes);
# otherwise the official files are downloaded at a pinned version and checked
# against the sha256 recorded here (equal to what the publisher lists) and,
# for installers, an Authenticode signature whose signer's name is exactly
# the publisher's, before they run, silently, for the current user only.
# Dot-sourced by setup.ps1; nothing runs on its own here.
#
# Pins: Python 3.12.10 (python.org), Brave 1.98.62 (its GitHub release; Brave
# updates itself after that), quickjs-ng 0.18.0 (its GitHub release). To move
# a pin, change the version, URL and hash together, from the publisher's page.

$PythonVersion = '3.12.10'
$PythonUrl = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-amd64.exe"
$PythonSha256 = '67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb'
$PythonSigner = 'Python Software Foundation'
$BraveUrl = 'https://github.com/brave/brave-browser/releases/download/v1.98.62/BraveBrowserStandaloneSilentSetup.exe'
$BraveSha256 = '335c34b06ebbb7997131fac4be4b6d01d720a2df52893a491b4014c0ee1c9be9'
$BraveSigner = 'Brave Software, Inc.'
$QjsUrl = 'https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/qjs-windows-x86_64.exe'
$QjsSha256 = 'ff03398d74ea6e6bd3a8e58058f7003225abcac229d7d57775b7aaae812a49c7'   # also video/jsruntimes.py

function Test-Installer {
    # Throws unless the file at $Path has the sha256 $Sha256 and, when
    # $Publisher is given, a valid Authenticode signature whose signer's
    # common name is exactly $Publisher.
    param([string]$Path, [string]$Sha256, [string]$Publisher)
    $hash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    if ($hash -ne $Sha256) { throw "$(Split-Path -Leaf $Path) is not the expected file (sha256 $hash)" }
    if ($Publisher) {
        $sig = Get-AuthenticodeSignature -FilePath $Path
        $signer = if ($sig.SignerCertificate) {
            $sig.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
        } else { '' }
        if ($sig.Status -ne 'Valid' -or $signer -cne $Publisher) {
            throw "$(Split-Path -Leaf $Path) is not signed by $Publisher (status $($sig.Status), signer '$signer')"
        }
    }
}

function Get-CheckedFile {
    # Downloads $Url to $Path and returns $Path, or deletes it and throws
    # when Test-Installer refuses it (a swapped download would fail here).
    param([string]$Url, [string]$Path, [string]$Sha256, [string]$Publisher)
    Write-Host "  downloading $(Split-Path -Leaf $Path)"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $Url -OutFile $Path -UseBasicParsing
    try {
        Test-Installer -Path $Path -Sha256 $Sha256 -Publisher $Publisher
    } catch {
        Remove-Item -LiteralPath $Path -ErrorAction SilentlyContinue
        throw "$_; not used"
    }
    Write-Host "  checked: sha256 matches$(if ($Publisher) { ", signed by $Publisher" })"
    return $Path
}

function Install-Python312 {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "  installing Python $PythonVersion through winget"
        & winget install --id Python.Python.3.12 -e --silent --accept-package-agreements --accept-source-agreements --scope user | Out-Null
        if (Test-Path (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe')) { return }
    }
    $exe = Get-CheckedFile -Url $PythonUrl -Path (Join-Path ([IO.Path]::GetTempPath()) "python-$PythonVersion-amd64.exe") `
        -Sha256 $PythonSha256 -Publisher $PythonSigner
    Write-Host "  installing Python $PythonVersion for this user"
    $p = Start-Process -FilePath $exe -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'Include_test=0', 'Include_doc=0' -Wait -PassThru
    Remove-Item $exe -ErrorAction SilentlyContinue
    if ($p.ExitCode -ne 0) { throw "the Python installer ended with code $($p.ExitCode)" }
}

function Test-Brave {
    (Test-Path (Join-Path $env:LOCALAPPDATA 'BraveSoftware\Brave-Browser\Application\brave.exe')) -or
    (Test-Path (Join-Path ${env:ProgramFiles} 'BraveSoftware\Brave-Browser\Application\brave.exe'))
}

function Install-Brave {
    # Brave's own silent installer first: it installs for the current user
    # without an admin prompt (winget's package asked for one, which hid
    # behind other windows and looked like a hang, 2026-11-12).
    try {
        $exe = Get-CheckedFile -Url $BraveUrl -Path (Join-Path ([IO.Path]::GetTempPath()) 'BraveBrowserStandaloneSilentSetup.exe') `
            -Sha256 $BraveSha256 -Publisher $BraveSigner
        Write-Host "  installing Brave for this user (about a minute, nothing to click)"
        $p = Start-Process -FilePath $exe -Wait -PassThru
        Remove-Item $exe -ErrorAction SilentlyContinue
        if (Test-Brave) { return }
        Write-Host "  the Brave installer ended with code $($p.ExitCode)"
    } catch {
        Write-Host "  Brave's installer could not be used: $_"
    }
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "  trying winget instead (this may ask for permission in a separate window)"
        & winget install --id Brave.Brave -e --silent --accept-package-agreements --accept-source-agreements | Out-Null
    }
}

function Install-Qjs {
    # quickjs-ng's qjs.exe for yt-dlp, kept when the right file is already
    # there. The app checks it again and runs a copy of it from its data
    # folder at Windows' Low integrity, so what it runs cannot write to the
    # user's files (app\twistedpair\video\jsruntimes.py).
    param([string]$Path)
    $ok = $false
    if (Test-Path $Path) {
        try { Test-Installer -Path $Path -Sha256 $QjsSha256; $ok = $true } catch { Write-Host "  replacing $(Split-Path -Leaf $Path): $_" }
    }
    if (-not $ok) {
        $tmp = "$Path.download"
        Get-CheckedFile -Url $QjsUrl -Path $tmp -Sha256 $QjsSha256 | Out-Null
        Move-Item -LiteralPath $tmp -Destination $Path -Force
    }
}
