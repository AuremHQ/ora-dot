<#
.SYNOPSIS
  Safe local update for ORA Dot on Windows (P0 reliability patch).
  Run ON THE PC, from the ora-dot git clone, with Teji's go.
  Never run from the VM — this script touches the live PC only.

  Two PC layouts exist — the script detects which one it is in:
    * Git clone (dev layout): repo root with .git, .venv, data\.
      This script runs here: git pull, pip install, frontend rebuild.
    * NSIS install (%LOCALAPPDATA%\ORA dot): NO git repo there —
      that layout is updated by re-running ORADotSetup.exe, NOT by
      this script. If this script finds no .git it stops and says so.

  What it does, in order:
    1. Backs up ora.sqlite3 (+WAL/SHM) + desktop-token + vault.key
       from the real data dir (ORA_DOT_DATA_DIR, else
       %LOCALAPPDATA%\ORA dot\data, else the repo's data\) to
       backups\<timestamp>\. (vault.key is the Vault encryption key:
       without it a restore brings back undecryptable ciphertext.)
    2. git pull --ff-only (refuses to overwrite local changes).
    3. pip install -r requirements.txt (repo .venv).
    4. Rebuilds the frontend (npm ci + npm run build).
    5. Restarts Dot via installer\launch-ora-dot.bat, then
       health-checks BOTH http://127.0.0.1:8898 and the public URL
       from local.env (ORA_DOT_PUBLIC_URL).
  local.env (gitignored) holds ORA_DOT_HOST / ORA_DOT_PUBLIC_URL, so
  an update never wipes them. It is read from the repo root first,
  then from the data dir (data wins).

.PARAMETER RepoDir
  The ora-dot repo folder on the PC. Defaults to the folder this
  script lives in (installer\..).

.PARAMETER SkipPull
  Skip the git pull (use when testing the script without updating).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File installer\update-local.ps1
#>
[CmdletBinding()]
param(
  [string]$RepoDir = (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)),
  [switch]$SkipPull
)

$ErrorActionPreference = "Stop"
Set-Location $RepoDir
Write-Host "ORA Dot safe update — repo: $RepoDir"

if (-not (Test-Path ".\.git")) {
  Write-Error "No .git in $RepoDir — this is not a git clone (probably the NSIS install in %LOCALAPPDATA%\ORA dot). Update that layout by re-running ORADotSetup.exe, not this script."
  exit 1
}

# --- 0. Resolve the real data dir + load local.env (gitignored).
if ($env:ORA_DOT_DATA_DIR) { $dataDir = $env:ORA_DOT_DATA_DIR }
elseif (Test-Path "$env:LOCALAPPDATA\ORA dot\data\ora.sqlite3") { $dataDir = "$env:LOCALAPPDATA\ORA dot\data" }
else { $dataDir = "$RepoDir\data" }
Write-Host "Data dir: $dataDir"

$publicUrl = $env:ORA_DOT_PUBLIC_URL
foreach ($envFile in @(".\local.env", "$dataDir\local.env")) {
  if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
      $line = $_.Trim()
      if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $k, $v = $line.Split("=", 2)
        $k = $k.Trim(); $v = $v.Trim().Trim('"', "'")
        if ($k -eq "ORA_DOT_PUBLIC_URL" -and -not $publicUrl) { $publicUrl = $v }
        if ($k -eq "ORA_DOT_HOST" -and -not $env:ORA_DOT_HOST) { $env:ORA_DOT_HOST = $v }
      }
    }
  }
}

# --- 1. Back up the database + desktop token + vault key (idempotent, timestamped).
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backupDir = "backups\$stamp"
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
foreach ($name in @("ora.sqlite3", "ora.sqlite3-wal", "ora.sqlite3-shm", "desktop-token", "vault.key", "desktop-state.json")) {
  $src = Join-Path $dataDir $name
  if (Test-Path $src) { Copy-Item $src (Join-Path $backupDir $name) }
}
Write-Host "Backup in $backupDir"

# --- 2. Stop Dot (the launcher's python + the tray companion,
# which runs as pythonw.exe) so files are not locked and the
# companion restarts with the new code.
Get-Process python, pythonw -ErrorAction SilentlyContinue |
  Where-Object { $_.Path -and ($_.Path -like "*\.venv\*" -or $_.Path -like "*\ORA dot\venv\*") } |
  Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

# --- 3. git pull --ff-only: refuses if local changes would be overwritten.
if (-not $SkipPull) {
  git pull --ff-only
  if ($LASTEXITCODE -ne 0) {
    Write-Error "git pull --ff-only failed — local changes or divergence. Restore from $backupDir if needed, fix, then re-run."
    exit 1
  }
}

# --- 4. Backend deps (repo .venv first, install venv second).
if (Test-Path ".\.venv\Scripts\python.exe") { $py = ".\.venv\Scripts\python.exe" }
elseif (Test-Path "$env:LOCALAPPDATA\ORA dot\venv\Scripts\python.exe") { $py = "$env:LOCALAPPDATA\ORA dot\venv\Scripts\python.exe" }
else { $py = "python" }
& $py -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Error "pip install failed."; exit 1 }

# --- 5. Frontend rebuild (fresh, reproducible install).
Set-Location frontend
npm ci
if ($LASTEXITCODE -ne 0) { Write-Error "npm ci failed."; exit 1 }
npm run build
if ($LASTEXITCODE -ne 0) { Write-Error "npm run build failed."; exit 1 }
if (-not (Test-Path ".\dist\index.html")) { Write-Error "frontend/dist/index.html missing after build."; exit 1 }
Set-Location $RepoDir

# --- 6. Restart Dot via the launcher (same way as a normal start).
Start-Process -FilePath "cmd.exe" -ArgumentList '/c', 'installer\launch-ora-dot.bat' -WindowStyle Hidden
Start-Sleep -Seconds 8

# --- 7. Health-check BOTH URLs. Both must answer 200.
# (The launcher's own check accepts 200 or 401; here 200 is required
# because a desktop-token request from this PC is authenticated.)
function Test-Health($url, $label) {
  try {
    $r = Invoke-WebRequest -Uri "$url/api/health" -UseBasicParsing -TimeoutSec 15
    if ($r.StatusCode -eq 200) { Write-Host "OK   $label $url"; return $true }
    Write-Host "FAIL $label $url returned $($r.StatusCode)"; return $false
  } catch {
    Write-Host "FAIL $label $url — $($_.Exception.Message)"; return $false
  }
}
$okLocal = Test-Health "http://127.0.0.1:8898" "loopback"
$okPublic = $true
if ($publicUrl) { $okPublic = Test-Health $publicUrl.TrimEnd("/") "public" }
else { Write-Host "NOTE no ORA_DOT_PUBLIC_URL in local.env — public check skipped (phone pairing will show loopback only)." }

if ($okLocal -and $okPublic) {
  Write-Host "Update done. Backup: $backupDir"
} else {
  Write-Error "Health check failed — Dot may not be up. Backup is in $backupDir. Check the launcher window / logs before retrying."
  exit 1
}
