param([switch]$Register, [switch]$Unregister, [switch]$Loop)
# ORA Dot watchdog v2 (2026-12-16) - Dot kabhi offline nahi.
# Chain: crash (listener gayab) -> loop 10s me pakadta hai -> hidden
# restart -> health 200/401 -> status.json online. Slow health par
# (listener zinda, Dot busy) kill nahi: hang streak 12 + kam se kam
# 300s (5 minute) lagatar hang ho tabhi restart (Teji order Dec 16
# raat: slow health par watchdog kill na kare).
# Backup chain: 1-minute one-shot task (boot S4U + logon) agar loop
# mar jaye; loop task khud bhi har 5 minute repetition se revive
# hota hai (MultipleInstances IgnoreNew, zinda loop disturb nahi).
# v1 sirf har 2 minute one-shot tha: ek health fail = turant kill,
# boot trigger nahi, restart-on-failure nahi.
$ErrorActionPreference = 'SilentlyContinue'
$InstallDir = $PSScriptRoot
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA 'ORA dot' }
$DataDir = Join-Path $env:LOCALAPPDATA 'ORA dot\data'
if (-not (Test-Path $DataDir)) { New-Item -ItemType Directory -Path $DataDir -Force | Out-Null }
$LogFile = Join-Path $DataDir 'watchdog.log'
$StatusFile = Join-Path $DataDir 'dot-status.json'
$HangStateFile = Join-Path $DataDir 'watchdog-hang-state.txt'
# Hang kill gate: dono shartein - 12 lagatar slow checks AUR 300s
# (4.5 minute) sustained hang. Sirf count hota to tez 500-jawab par
# ~2.5 minute me kill ho jata; time gate use rokta hai.
$HangStreakLimit = 12
$HangMinSeconds = 300
$script:LastRestartAt = $null
$script:RestartCount = 0

function Log($msg) {
  $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
  Add-Content -Path $LogFile -Value $line -Encoding UTF8
  # Log rotation: 512 KB se bada ho to last 200 lines rakho.
  try {
    if ((Get-Item $LogFile).Length -gt 524288) {
      Get-Content $LogFile -Tail 200 | Set-Content $LogFile -Encoding UTF8
    }
  } catch {}
}

function Get-Health {
  try {
    $resp = Invoke-WebRequest -Uri 'http://127.0.0.1:8898/api/health' -UseBasicParsing -TimeoutSec 5
    return [int]$resp.StatusCode
  } catch {
    if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
    return 0
  }
}

function Test-Healthy($code) { return ($code -eq 200 -or $code -eq 401) }

function Get-DotPid {
  $conn = Get-NetTCPConnection -LocalPort 8898 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($conn) { return $conn.OwningProcess }
  return $null
}

function Write-Status($code, $mode) {
  $state = if (Test-Healthy $code) { 'online' } else { 'offline' }
  $obj = [ordered]@{
    state = $state
    health = $code
    checkedAt = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    dotPid = (Get-DotPid)
    watchdogMode = $mode
    watchdogPid = $PID
    lastRestartAt = $script:LastRestartAt
    restartsThisSession = $script:RestartCount
  }
  try { ($obj | ConvertTo-Json) | Set-Content -Path $StatusFile -Encoding UTF8 } catch {}
}

function Clear-HangState {
  Remove-Item -Path $HangStateFile -Force -ErrorAction SilentlyContinue
}

# One-shot backup ke liye hang yaad: loop mar jaye to bhi busy Dot
# turant kill nahi hota, par 300s lagatar hang par restart hota hai.
# State = "pid|first-seen-iso"; pid badla to ghadi dobara shuru.
function Test-HangExpired($dotPid) {
  $now = Get-Date
  try {
    if (Test-Path $HangStateFile) {
      $parts = (Get-Content $HangStateFile -Raw).Trim().Split('|')
      if ($parts.Count -eq 2 -and [int]$parts[0] -eq [int]$dotPid) {
        $since = [DateTime]::Parse($parts[1])
        return (($now - $since).TotalSeconds -ge $HangMinSeconds)
      }
    }
  } catch {}
  "$dotPid|$($now.ToString('o'))" | Set-Content -Path $HangStateFile -Encoding UTF8
  return $false
}

function Ensure-Ollama {
  try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:11434/api/version' -UseBasicParsing -TimeoutSec 5
    if ([int]$r.StatusCode -eq 200) { return }
  } catch {}
  $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
  if (-not (Test-Path $ollama)) {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { $ollama = $cmd.Source }
  }
  if (Test-Path $ollama) {
    Log 'ollama down, hidden start kar raha hu'
    Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden
    Start-Sleep -Seconds 3
  }
}

function Restart-Dot($code) {
  Log "health=$code down, restart kar raha hu"
  Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'ora_dot\.main' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
  Start-Sleep -Seconds 2
  Ensure-Ollama
  $env:ORA_DOT_DATA_DIR = $DataDir
  $env:PYTHONPATH = Join-Path $InstallDir 'backend'
  if (-not $env:ORA_DOT_MODEL) { $env:ORA_DOT_MODEL = 'qwen3:8b' }
  # ORA_DOT_HOST / ORA_DOT_PUBLIC_URL launch bat se padho (PC-local setup).
  # v1 ye nahi karta tha: watchdog-restart ke baad Dot sirf local par
  # sunta tha, phone/public link dead, local health phir bhi green.
  # Values yahan hardcode/print nahi hoti, bat hi source of truth hai.
  $bat = Join-Path $InstallDir 'launch-ora-dot.bat'
  if (Test-Path $bat) {
    foreach ($line in Get-Content $bat) {
      if ($line -match '^\s*set\s+"?(ORA_DOT_HOST|ORA_DOT_PUBLIC_URL)=([^"]+)"?\s*$') {
        if (-not [Environment]::GetEnvironmentVariable($Matches[1])) {
          [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
        }
      }
    }
  }
  $pyw = Join-Path $InstallDir 'venv\Scripts\pythonw.exe'
  $py = Join-Path $InstallDir 'venv\Scripts\python.exe'
  $exe = if (Test-Path $pyw) { $pyw } else { $py }
  $out = Join-Path $DataDir 'server-watchdog.log'
  $err = Join-Path $DataDir 'server-watchdog.err.log'
  Start-Process -FilePath $exe -ArgumentList '-m','ora_dot.main' -WorkingDirectory $InstallDir -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err
  $script:LastRestartAt = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
  $script:RestartCount++
  for ($i=0; $i -lt 24; $i++) {
    Start-Sleep -Seconds 5
    $c = Get-Health
    if (Test-Healthy $c) { Log "restart OK health=$c"; return $true }
  }
  Log 'restart FAIL health nahi aaya'
  return $false
}

# Firewall: Windows pythonw.exe par Block rule laga de to phone/public
# link 502 ho jata hai, par local health (127.0.0.1) green rehti hai -
# watchdog ko Dot healthy dikhta hai, asal break kabhi fix nahi hota
# (Dec 17 08:52 EST proof). -Register isliye venv pythonw ke Block
# rules hatata hai (Block, Allow ko hara deta hai) aur TCP 8898 ke
# liye scoped Allow rule banata hai. Firewall badalna admin ka kaam
# hai, installer user-level hai: fail ho to log me sach likho, install
# fail mat karo - local Dot phir bhi chalega.
function Ensure-FirewallRule {
  try {
    $pyw = Join-Path $InstallDir 'venv\Scripts\pythonw.exe'
    if (-not (Test-Path $pyw)) {
      Log 'firewall: venv pythonw nahi mila, rule skip'
      return
    }
    try {
      Get-NetFirewallRule -Direction Inbound -Action Block -ErrorAction Stop | ForEach-Object {
        $prog = ($_ | Get-NetFirewallApplicationFilter).Program
        if ($prog -and $prog -ieq $pyw) {
          $_ | Remove-NetFirewallRule
          Log "firewall: pythonw Block rule hataya ($($_.DisplayName))"
        }
      }
    } catch {
      Log "firewall: Block rule check fail: $($_.Exception.Message)"
    }
    $existing = Get-NetFirewallRule -DisplayName 'ORA Dot (pythonw)' -ErrorAction SilentlyContinue
    if (-not $existing) {
      New-NetFirewallRule -DisplayName 'ORA Dot (pythonw)' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8898 -Program $pyw -Profile Private,Public | Out-Null
      Log 'firewall: ORA Dot (pythonw) Allow rule banaya (TCP 8898)'
    }
  } catch {
    Log "firewall: Allow rule nahi ban paya (admin chahiye hoga): $($_.Exception.Message) - local Dot chalega, phone/public link block ho sakta hai"
  }
}

function Remove-FirewallRule {
  try {
    Get-NetFirewallRule -DisplayName 'ORA Dot (pythonw)' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  } catch {
    Log "firewall: Allow rule hatana fail: $($_.Exception.Message)"
  }
}

# Installer hooks: -Register dono tasks banata hai, -Unregister hatata hai.
if ($Register -or $Unregister) {
  try {
    if ($Unregister) {
      Unregister-ScheduledTask -TaskName 'ORA Dot Watchdog' -Confirm:$false -ErrorAction SilentlyContinue
      Unregister-ScheduledTask -TaskName 'ORA Dot Watchdog Loop' -Confirm:$false -ErrorAction SilentlyContinue
      Remove-FirewallRule
      exit 0
    }
    Ensure-FirewallRule
    $self = Join-Path $InstallDir 'watchdog.ps1'
    # Task 1: one-shot backup - boot (S4U, login se pehle) + logon + har 1 min.
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$self`""
    $tBoot = New-ScheduledTaskTrigger -AtStartup
    $tBoot.Delay = 'PT30S'
    $tLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $tEvery = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 3650)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited
    Register-ScheduledTask -TaskName 'ORA Dot Watchdog' -Action $action -Trigger $tBoot,$tLogon,$tEvery -Settings $settings -Principal $principal -Force | Out-Null
    # Task 2: fast loop - logon par, 10s poll, status isi se.
    $actionLoop = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$self`" -Loop"
    $tLoop = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $tLoop.Delay = 'PT10S'
    # Self-revival: loop kill/crash ho jaye to 5 minute ke andar
    # repetition trigger use dobara uthata hai; loop zinda ho to
    # MultipleInstances IgnoreNew naya instance rok deta hai.
    $tLoopEvery = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
    $settingsLoop = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
    $principalLoop = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName 'ORA Dot Watchdog Loop' -Action $actionLoop -Trigger $tLoop,$tLoopEvery -Settings $settingsLoop -Principal $principalLoop -Force | Out-Null
    exit 0
  } catch { Log "register FAIL: $($_.Exception.Message)"; exit 1 }
}

if ($Loop) {
  $mutex = New-Object System.Threading.Mutex($false, 'Global\ORADotWatchdogLoop')
  if (-not $mutex.WaitOne(0)) { exit 0 }
  try {
    Log 'watchdog loop start (10s poll)'
    $failStreak = 0
    $hangStreak = 0
    $hangSince = $null
    while ($true) {
      $code = Get-Health
      if (Test-Healthy $code) {
        if ($failStreak -gt 0 -or $hangStreak -gt 0) { Log "health wapas OK health=$code" }
        $failStreak = 0
        $hangStreak = 0
        $hangSince = $null
        Clear-HangState
        Write-Status $code 'loop'
        Start-Sleep -Seconds 10
      } else {
        # Ek jhootha fail restart na kare: 3s baad dobara check.
        Start-Sleep -Seconds 3
        $code2 = Get-Health
        if (Test-Healthy $code2) { $failStreak = 0; $hangStreak = 0; $hangSince = $null; Clear-HangState; Write-Status $code2 'loop'; continue }
        Write-Status $code2 'loop'
        if (Get-DotPid) {
          # Listener zinda, health slow = busy/hung. Busy Dot ko turant
          # kill karna in-flight kaam bigaadta hai: 12 lagatar slow
          # checks AUR 300s (5 minute) sustained hang ke baad hi
          # restart. Crash (listener gayab) neeche turant restart hota hai.
          if (-not $hangSince) { $hangSince = Get-Date }
          $hangStreak++
          $hangSecs = [int]((Get-Date) - $hangSince).TotalSeconds
          if ($hangStreak -lt $HangStreakLimit -or $hangSecs -lt $HangMinSeconds) {
            if ($hangStreak -eq 1) { Log "health=$code2 slow, listener zinda hai, wait kar raha hu (kill gate: $HangStreakLimit checks + ${HangMinSeconds}s)" }
            Start-Sleep -Seconds 10
            continue
          }
          Log "health=$code2 lagatar hang ${hangSecs}s ($hangStreak checks), restart kar raha hu"
          $hangStreak = 0
          $hangSince = $null
          Clear-HangState
        } else {
          $hangStreak = 0
          $hangSince = $null
          Clear-HangState
        }
        $failStreak++
        $ok = Restart-Dot $code2
        Write-Status (Get-Health) 'loop'
        if (-not $ok) {
          $backoff = [Math]::Min(30 * $failStreak, 120)
          Log "restart fail, $backoff sec backoff"
          Start-Sleep -Seconds $backoff
        }
      }
    }
  } finally { $mutex.ReleaseMutex() }
}

# One-shot (boot/logon/1-min backup). Loop zinda hai to wahi sambhalega.
$loopMutex = New-Object System.Threading.Mutex($false, 'Global\ORADotWatchdogLoop')
$loopAlive = -not $loopMutex.WaitOne(0)
if (-not $loopAlive) { $loopMutex.ReleaseMutex() }
$mutex = New-Object System.Threading.Mutex($false, 'Global\ORADotWatchdog')
if (-not $mutex.WaitOne(0)) { exit 0 }
try {
  $code = Get-Health
  if (Test-Healthy $code) {
    Clear-HangState
    if (-not $loopAlive) { Write-Status $code 'oneshot' }
    exit 0
  }
  if ($loopAlive) { exit 0 }
  $dotPid = Get-DotPid
  if ($dotPid) {
    # Listener zinda, health slow: busy Dot turant kill nahi hoga.
    # Hang state file pehli slow-check ka time rakhti hai; wahi pid
    # 300s (5 minute) lagatar slow rahe tabhi restart. Loop zinda
    # ho to upar hi exit ho gaya, ye sirf loop-dead backup hai.
    if (-not (Test-HangExpired $dotPid)) {
      Log "oneshot: health=$code slow, listener zinda, restart skip (hang gate ${HangMinSeconds}s)"
      Write-Status $code 'oneshot'
      exit 0
    }
    Log "oneshot: health=$code lagatar hang ${HangMinSeconds}s+, restart kar raha hu"
    Clear-HangState
  } else {
    Clear-HangState
  }
  $ok = Restart-Dot $code
  Write-Status (Get-Health) 'oneshot'
  if ($ok) { exit 0 } else { exit 1 }
} finally { $mutex.ReleaseMutex() }
