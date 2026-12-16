param([switch]$Register, [switch]$Unregister)
# ORA Dot watchdog - har 2 minute scheduled task se chalta hai.
# Health fail ho to Dot ko hidden (bina window) dobara start karta hai.
# Root cause (Dec 16): koi watchdog nahi tha, server minimized console
# window me chalta tha - window band/crash = Dot band, koi restart nahi.
$ErrorActionPreference = 'SilentlyContinue'
# Install folder = jahan ye script hai (installer payload root).
$InstallDir = $PSScriptRoot
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA 'ORA dot' }
# Data folder launcher (launch-ora-dot.bat) jaisa hi: per-user app-data.
$DataDir = Join-Path $env:LOCALAPPDATA 'ORA dot\data'
if (-not (Test-Path $DataDir)) { New-Item -ItemType Directory -Path $DataDir -Force | Out-Null }
$LogFile = Join-Path $DataDir 'watchdog.log'
function Log($msg) {
  $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
  Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

# Installer hooks: -Register task banata hai (logon + har 2 minute),
# -Unregister uninstall par task hatata hai. NSIS sirf ye chalata hai,
# saari Register-ScheduledTask logic yahin hai (quoting saaf rehta hai).
if ($Register -or $Unregister) {
  try {
    if ($Unregister) {
      Unregister-ScheduledTask -TaskName 'ORA Dot Watchdog' -Confirm:$false -ErrorAction SilentlyContinue
      exit 0
    }
    $self = Join-Path $InstallDir 'watchdog.ps1'
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$self`""
    $t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 3650)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'ORA Dot Watchdog' -Action $action -Trigger $t1,$t2 -Settings $settings -Force | Out-Null
    exit 0
  } catch { exit 1 }
}

# Ek time par ek hi watchdog
$mutex = New-Object System.Threading.Mutex($false, 'Global\ORADotWatchdog')
if (-not $mutex.WaitOne(0)) { exit 0 }
try {
  $code = 0
  try {
    $resp = Invoke-WebRequest -Uri 'http://127.0.0.1:8898/api/health' -UseBasicParsing -TimeoutSec 10
    $code = [int]$resp.StatusCode
  } catch {
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
  }
  if ($code -eq 200 -or $code -eq 401) { exit 0 }
  Log "health=$code down, restart kar raha hu"
  # Purana atka process saaf karo
  Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'ora_dot\.main' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
  Start-Sleep -Seconds 2
  $env:ORA_DOT_DATA_DIR = $DataDir
  $env:PYTHONPATH = Join-Path $InstallDir 'backend'
  if (-not $env:ORA_DOT_MODEL) { $env:ORA_DOT_MODEL = 'qwen3:8b' }
  # ORA_DOT_HOST / ORA_DOT_PUBLIC_URL: jo environment me pehle se set hai
  # wahi rehne do (PC-local setup), yahan hardcode nahi karte.
  $pyw = Join-Path $InstallDir 'venv\Scripts\pythonw.exe'
  $py = Join-Path $InstallDir 'venv\Scripts\python.exe'
  $exe = if (Test-Path $pyw) { $pyw } else { $py }
  $out = Join-Path $DataDir 'server-watchdog.log'
  $err = Join-Path $DataDir 'server-watchdog.err.log'
  Start-Process -FilePath $exe -ArgumentList '-m','ora_dot.main' -WorkingDirectory $InstallDir -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err
  for ($i=0; $i -lt 24; $i++) {
    Start-Sleep -Seconds 5
    $c = 0
    try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8898/api/health' -UseBasicParsing -TimeoutSec 5; $c = [int]$r.StatusCode }
    catch { if ($_.Exception.Response) { $c = [int]$_.Exception.Response.StatusCode } }
    if ($c -eq 200 -or $c -eq 401) { Log "restart OK health=$c"; exit 0 }
  }
  Log "restart FAIL health nahi aaya"
} finally { $mutex.ReleaseMutex() }
