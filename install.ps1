# Installs the standalone quark.exe on Windows (no Python needed).
#
#   irm https://raw.githubusercontent.com/rmoya81/Quark/main/install.ps1 | iex
#   .\install.ps1 -Version v0.7.0
#
# Downloads quark-windows-x64.exe from a GitHub Release, checks its SHA-256, installs it
# as quark.exe in -InstallDir and adds that folder to the user PATH. Safe to re-run: it
# replaces the previous quark.exe, which is also how you update.
param(
    [string]$Version = "latest",
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "Programs\Quark"),
    # A local quark-windows-x64.exe (with its .sha256 next to it) instead of a download.
    [string]$Source = ""
)

# A child scope, so that `irm ... | iex` doesn't leave these preferences set in your session.
& {
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $asset = "quark-windows-x64.exe"
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    $target = Join-Path $InstallDir "quark.exe"
    $download = "$target.download"
    $checksum = "$target.sha256"

    try {
        if ($Source) {
            Copy-Item -Force $Source $download
            Copy-Item -Force "$Source.sha256" $checksum
        } else {
            if ($Version -eq "latest") {
                $url = "https://github.com/rmoya81/Quark/releases/latest/download/$asset"
            } else {
                $url = "https://github.com/rmoya81/Quark/releases/download/$Version/$asset"
            }
            Write-Host "Downloading $url"
            Invoke-WebRequest -Uri $url -OutFile $download -UseBasicParsing
            Invoke-WebRequest -Uri "$url.sha256" -OutFile $checksum -UseBasicParsing
        }

        $expected = ((Get-Content -Raw $checksum).Trim() -split '\s+')[0].ToUpperInvariant()
        $actual = (Get-FileHash -Algorithm SHA256 $download).Hash.ToUpperInvariant()
        if ($expected -ne $actual) {
            throw "Checksum mismatch for $asset (expected $expected, got $actual); nothing was installed."
        }
        Move-Item -Force $download $target
    } finally {
        Remove-Item -Force -ErrorAction SilentlyContinue $download, $checksum
    }

    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) { $userPath = "" }
    $entries = @($userPath -split ";" | Where-Object { $_ })
    if ($entries -notcontains $InstallDir) {
        [Environment]::SetEnvironmentVariable("Path", (($entries + $InstallDir) -join ";"), "User")
        Write-Host "Added $InstallDir to your user PATH; open a new terminal to use 'quark'."
    }
    if (($env:Path -split ";") -notcontains $InstallDir) {
        $env:Path = "$env:Path;$InstallDir"
    }

    & $target --version
    Write-Host "Installed $target"
}
