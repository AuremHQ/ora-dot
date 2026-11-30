# Build the ORA dot Windows installer on a Windows PC.
# Needs: Python 3.12+ on PATH. NSIS is downloaded (portable) if makensis
# is not already installed. Output: installer\ORADotSetup.exe
#
# Optional code signing (see installer/SIGNING.md): pass -SignThumbprint
# (certificate thumbprint in the Windows cert store) or -SignPfx (path to
# a .pfx file) — or set $env:ORA_DOT_SIGN_THUMBPRINT / $env:ORA_DOT_SIGN_PFX
# (+ $env:ORA_DOT_SIGN_PFX_PASSWORD). With nothing configured the build
# stays unsigned, exactly as today.
param(
    [string]$SignThumbprint = $env:ORA_DOT_SIGN_THUMBPRINT,
    [string]$SignPfx = $env:ORA_DOT_SIGN_PFX,
    [string]$SignPfxPassword = $env:ORA_DOT_SIGN_PFX_PASSWORD
)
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
        Invoke-WebRequest -Uri "https://downloads.sourceforge.net/project/nsis/NSIS%203/3.09/nsis-3.09.zip" -OutFile $zip
        Expand-Archive -Path $zip -DestinationPath $nsisDir -Force
    }
    $makensis = Join-Path $nsisDir "makensis.exe"
    if (-not (Test-Path $makensis)) {
        # The zip extracts into nsis-3.09/ inside the target dir.
        $makensis = Join-Path $nsisDir "nsis-3.09\makensis.exe"
    }
}
& $makensis (Join-Path $root "installer\ora-dot.nsi")
$installer = Join-Path $root "installer\ORADotSetup.exe"
Get-Item $installer | Format-List Name, Length, LastWriteTime

# --- Optional code signing (installer/SIGNING.md) --------------------------
# Signs installer\ORADotSetup.exe with signtool when a certificate is
# configured. Without one the build stays unsigned, exactly as before.
# The uninstaller (Uninstall.exe) is NOT signed: NSIS creates it on the
# user's PC at install time (WriteUninstaller), so no signed file exists
# at build time — and SmartScreen checks the downloaded installer, not
# the locally created uninstaller.
if ($SignThumbprint -or $SignPfx) {
    $signtool = Get-Command signtool -ErrorAction SilentlyContinue
    if (-not $signtool) {
        # Windows SDK / VS Build Tools layout:
        # ...\Windows Kits\10\bin\<version>\x64\signtool.exe
        $kits = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
        if (Test-Path $kits) {
            $signtool = Get-ChildItem -Recurse -Filter signtool.exe $kits -ErrorAction SilentlyContinue |
                Where-Object { $_.FullName -match '\\x64\\' } |
                Select-Object -First 1 -ExpandProperty FullName
        }
    }
    if (-not $signtool) {
        throw "Signing was requested but signtool.exe was not found. Install the Windows SDK (or VS Build Tools) and run the build again — or remove the signing configuration to build unsigned."
    }
    # RFC 3161 timestamp so the signature stays valid after the
    # certificate expires. DigiCert's server works for any CA's cert.
    $timestampUrl = "http://timestamp.digicert.com"
    $signArgs = @("sign", "/fd", "SHA256", "/td", "SHA256", "/tr", $timestampUrl)
    if ($SignThumbprint) {
        $thumb = $SignThumbprint -replace '\s', ''
        Write-Host "Signing installer\ORADotSetup.exe (thumbprint $thumb)..."
        $signArgs += @("/sha1", $thumb)
    }
    else {
        Write-Host "Signing installer\ORADotSetup.exe (PFX $SignPfx)..."
        $signArgs += @("/f", $SignPfx)
        if ($SignPfxPassword) { $signArgs += @("/p", $SignPfxPassword) }
    }
    $signArgs += $installer
    & $signtool @signArgs
    if ($LASTEXITCODE -ne 0) { throw "signtool sign failed (exit code $LASTEXITCODE)." }
    Write-Host "Verifying signature..."
    & $signtool verify /pa /v $installer
    if ($LASTEXITCODE -ne 0) { throw "signtool verify failed (exit code $LASTEXITCODE)." }
}
else {
    Write-Host "Signing skipped: no certificate configured (see installer/SIGNING.md)."
}
