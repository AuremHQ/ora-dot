# Build the ORA dot Windows installer on a Windows PC.
# Needs: Python 3.12+ on PATH. NSIS is downloaded (portable) if makensis
# is not already installed. Output: installer\ORADotSetup.exe
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

python installer/package.py

$makensis = Get-Command makensis -ErrorAction SilentlyContinue
if (-not $makensis) {
    $nsisDir = Join-Path $env:TEMP "nsis-portable"
    if (-not (Test-Path (Join-Path $nsisDir "makensis.exe"))) {
        Write-Host "Downloading NSIS (portable)..."
        New-Item -ItemType Directory -Force -Path $nsisDir | Out-Null
        $zip = Join-Path $env:TEMP "nsis.zip"
        Invoke-WebRequest -Uri "https://sourceforge.net/projects/nsis/files/NSIS%203/3.09/nsis-3.09.zip/download" -OutFile $zip
        Expand-Archive -Path $zip -DestinationPath $nsisDir -Force
    }
    $makensis = Join-Path $nsisDir "makensis.exe"
    if (-not (Test-Path $makensis)) {
        # The zip extracts into nsis-3.09/ inside the target dir.
        $makensis = Join-Path $nsisDir "nsis-3.09\makensis.exe"
    }
}
& $makensis (Join-Path $root "installer\ora-dot.nsi")
Get-Item installer/ORADotSetup.exe | Format-List Name, Length, LastWriteTime
