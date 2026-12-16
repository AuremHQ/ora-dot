# ORA Dot permanent link - one-time tunnel setup on the PC.
#
# Chunk 1 of the permanent-link plan (docs/permanent-link.md).
# Run this ONCE, by hand, on the PC that runs Dot. It does not run
# by itself and nothing here is automatic.
#
# What it does, step by step, stopping at the first problem:
#   1. Checks cloudflared is installed.
#   2. Checks Dot answers on http://127.0.0.1:8898/api/health.
#   3. You sign in to Cloudflare in the browser (only manual step).
#   4. Creates the named tunnel "ora-dot" (skipped if it exists).
#   5. Routes dot.auremcto.com to the tunnel. This needs the
#      auremcto.com zone in that Cloudflare account, proxied.
#   6. Writes %USERPROFILE%\.cloudflared\config.yml - but ONLY if
#      no config is there yet. An existing config is never touched.
#   7. Sets ORA_DOT_PUBLIC_URL=https://dot.auremcto.com for your
#      user, so the pairing QR points at the permanent link.
#   8. Installs cloudflared as a Windows service so the link comes
#      back after a reboot (needs an admin PowerShell; if this
#      window is not admin, it prints the one command to run).
#
# Secrets: the tunnel credentials JSON stays in .cloudflared on
# this PC. Never copy it into the repo, chat, or email.

$ErrorActionPreference = "Stop"

$Hostname = "dot.auremcto.com"
$PublicUrl = "https://dot.auremcto.com"
$LocalHealth = "http://127.0.0.1:8898/api/health"
$TunnelName = "ora-dot"
$CloudflaredDir = Join-Path $env:USERPROFILE ".cloudflared"
$ConfigPath = Join-Path $CloudflaredDir "config.yml"

function Fail($Message) {
    Write-Host ""
    Write-Host "STOP: $Message" -ForegroundColor Red
    Write-Host "Nothing was changed past this point. Fix the above, then run this script again."
    exit 1
}

# 1. cloudflared present?
$cloudflared = Get-Command cloudflared -ErrorAction SilentlyContinue
if (-not $cloudflared) {
    Fail "cloudflared is not installed. Install it from Cloudflare (winget install Cloudflare.cloudflared), then run this script again."
}
Write-Host "cloudflared found: $($cloudflared.Source)"

# 2. Dot itself up on loopback?
try {
    $health = Invoke-WebRequest -Uri $LocalHealth -UseBasicParsing -TimeoutSec 5
    if ($health.StatusCode -ne 200) { Fail "Dot answered $($health.StatusCode) on $LocalHealth. Start Dot first." }
} catch {
    Fail "Dot did not answer on $LocalHealth. Start Dot first, then run this script again."
}
Write-Host "Dot is up on 127.0.0.1:8898."

# 3. Cloudflare sign-in (browser opens once). Skipped if already done.
if (-not (Test-Path (Join-Path $CloudflaredDir "cert.pem"))) {
    Write-Host "Opening the browser for Cloudflare sign-in. Pick the account that holds auremcto.com."
    cloudflared tunnel login
    if ($LASTEXITCODE -ne 0) { Fail "Cloudflare sign-in did not finish." }
} else {
    Write-Host "Cloudflare sign-in already done (cert.pem present)."
}

# 4. Named tunnel. Reuse it if it already exists.
$tunnelList = cloudflared tunnel list 2>$null | Out-String
if ($tunnelList -match [regex]::Escape($TunnelName)) {
    Write-Host "Tunnel '$TunnelName' already exists - reusing it."
} else {
    cloudflared tunnel create $TunnelName
    if ($LASTEXITCODE -ne 0) { Fail "Could not create tunnel '$TunnelName'." }
}

# Find the tunnel id from its credentials file name (<id>.json).
$credFile = Get-ChildItem -Path $CloudflaredDir -Filter "*.json" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $credFile) { Fail "No tunnel credentials file in $CloudflaredDir. The tunnel create step did not finish." }
$TunnelId = [System.IO.Path]::GetFileNameWithoutExtension($credFile.Name)
Write-Host "Tunnel id: $TunnelId"

# 5. DNS route. Fails plainly if auremcto.com is not a proxied zone
#    in this Cloudflare account - that is a DNS decision, not a
#    script problem. See docs/permanent-link.md.
cloudflared tunnel route dns $TunnelName $Hostname
if ($LASTEXITCODE -ne 0) {
    Fail "DNS route for $Hostname failed. The auremcto.com zone must be in this Cloudflare account and proxied (orange cloud). Nothing else was changed."
}
Write-Host "$Hostname now routes to the tunnel."

# 6. Config - write once, never overwrite.
if (Test-Path $ConfigPath) {
    Write-Host "config.yml already exists at $ConfigPath - leaving it exactly as it is."
    Write-Host "Check by hand that it routes $Hostname to http://127.0.0.1:8898."
} else {
    $config = @"
tunnel: $TunnelId
credentials-file: $($credFile.FullName)

ingress:
  - hostname: $Hostname
    service: http://127.0.0.1:8898
  - service: http_status:404
"@
    # UTF-8 without BOM: a BOM breaks config parsers silently.
    [System.IO.File]::WriteAllText($ConfigPath, $config, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Wrote $ConfigPath"
}

# 7. Pairing QR should point at the permanent link from now on.
[Environment]::SetEnvironmentVariable("ORA_DOT_PUBLIC_URL", $PublicUrl, "User")
Write-Host "ORA_DOT_PUBLIC_URL set to $PublicUrl (takes effect when Dot restarts)."

# 8. Service install so the link survives reboots.
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    cloudflared service install
    if ($LASTEXITCODE -ne 0) { Fail "cloudflared service install failed. The tunnel config is ready; run 'cloudflared tunnel run $TunnelName' by hand to test." }
    Write-Host "cloudflared service installed - the link comes back after reboot."
} else {
    Write-Host ""
    Write-Host "One step left, needs an admin PowerShell:"
    Write-Host "    cloudflared service install"
    Write-Host "Until then, test by hand:  cloudflared tunnel run $TunnelName"
}

Write-Host ""
Write-Host "Done. Restart Dot, then open $PublicUrl on the phone."
Write-Host "First visit still asks for pairing - that gate stays until Chunk 2."
Write-Host "Check any time with check-dot-link.ps1 in this folder."
