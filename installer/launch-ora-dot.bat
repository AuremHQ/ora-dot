@echo off
REM ORA dot launcher — starts the app on this PC.
REM
REM What it does, in order:
REM   0. Checks whether ORA dot is already running — if it is, this
REM      launcher just opens it in the browser instead of starting
REM      a second server.
REM   1. Makes sure Ollama is running (starts it hidden if not).
REM   2. Pulls the default model qwen3:8b the first time (about 5 GB,
REM      once only — skipped on later starts when it is already there).
REM   3. Starts the ORA dot server on http://127.0.0.1:8898.
REM   4. Waits until the server answers its health check, then opens
REM      the app in the default browser.
REM The first run shows the owner setup screen. The PC must stay on
REM while the app is used, same as the harness mobile link.
setlocal

REM Install folder = the folder this file lives in.
set "INSTALL_DIR=%~dp0"
set "INSTALL_DIR=%INSTALL_DIR:~0,-1%"
set "VENV_PY=%INSTALL_DIR%\venv\Scripts\python.exe"
set "VENV_PYW=%INSTALL_DIR%\venv\Scripts\pythonw.exe"
set "DATA_DIR=%LOCALAPPDATA%\ORA dot\data"
set "ORA_DOT_DATA_DIR=%DATA_DIR%"
set "PYTHONPATH=%INSTALL_DIR%\backend"
set "ORA_DOT_MODEL=qwen3:8b"
set "HEALTH_URL=http://127.0.0.1:8898/api/health"

if not exist "%VENV_PY%" (
    echo ORA dot is not installed properly — venv\Scripts\python.exe is missing.
    echo Please run the ORA dot installer again.
    pause
    exit /b 1
)

REM --- 0. Is ORA dot already running? ---
REM The server may already be up (started by this launcher before, or by
REM another process). Never start a second server: probe the health
REM endpoint first. The check exits 10 when Dot answers, 20 when some
REM other program owns port 8898, 0 when the port is free. Any other
REM exit means the check itself failed — warn and continue with the
REM normal start (the old behaviour), never refuse silently.
"%VENV_PY%" -m ora_dot.single_instance probe
if errorlevel 20 (
    echo Port 8898 is already in use by another program, not ORA dot.
    echo Close that program or change its port, then run this launcher again.
    pause
    exit /b 1
)
if errorlevel 10 goto :already_running
if errorlevel 1 (
    echo WARNING: the already-running check failed, so this launcher
    echo cannot tell whether ORA dot is already up. Continuing anyway.
)

REM Health checks below need curl: the wait for the server, and the
REM wait for another launcher's start. Fail fast here, before Ollama
REM or the server start, so a missing curl never leaves a server
REM running that this launcher cannot verify.
where curl >nul 2>nul
if errorlevel 1 (
    echo curl.exe is not on PATH, so this launcher cannot check whether
    echo the server is up. Please run Windows Update, then run this
    echo launcher again.
    pause
    exit /b 1
)

REM --- 1. Ollama must be running. ---
where ollama >nul 2>nul
if errorlevel 1 (
    echo Ollama is not on PATH. Please install Ollama from https://ollama.com
    echo and run this launcher again.
    pause
    exit /b 1
)
ollama list >nul 2>nul
if errorlevel 1 (
    echo Starting Ollama...
    start /min "" ollama serve
    REM Wait up to 30 seconds for Ollama to answer.
    for /L %%i in (1,1,15) do (
        ping -n 3 127.0.0.1 >nul 2>nul
        ollama list >nul 2>nul
        if not errorlevel 1 goto :ollama_up
    )
    echo Ollama did not start. Please start it by hand, then run this launcher again.
    pause
    exit /b 1
)
:ollama_up

REM --- 2. Default model, first run only. ---
ollama list 2>nul | findstr /C:"qwen3:8b" >nul
if errorlevel 1 (
    echo First run: downloading the qwen3:8b model, about 5 GB, once only...
    ollama pull qwen3:8b
    if errorlevel 1 (
        echo The model download failed. Check the internet connection
        echo and run this launcher again.
        pause
        exit /b 1
    )
)

REM --- 3. Claim the start, then start the server. ---
REM Two launchers clicked at the same instant both see a free port.
REM The start-lock makes only one the starter: the loser waits for
REM the winner's server to answer, then attaches to it instead of
REM starting a second one. If the check itself fails, warn and start
REM anyway — the probe above is the main guard, and the lock only
REM covers the double-click race. The claim re-probes the port first:
REM a server that appeared after the step-0 probe is attached to (or
REM refused) instead of started over, and the lock is released.
"%VENV_PY%" -m ora_dot.single_instance claim
if errorlevel 30 goto :wait_for_other_start
if errorlevel 20 (
    echo Port 8898 is already in use by another program, not ORA dot.
    echo Close that program or change its port, then run this launcher again.
    pause
    exit /b 1
)
if errorlevel 10 goto :already_running
if errorlevel 1 (
    echo WARNING: the start-lock check failed. Continuing without it.
)
echo Starting ORA dot on http://127.0.0.1:8898 ...
REM Server pythonw hidden chalta hai, koi console window nahi - window
REM band hone se server nahi marta (Dec 16 root cause). Output data
REM folder ke server.log / server.err.log me jata hai. Crash ho jaye
REM to "ORA Dot Watchdog" scheduled task 2 minute ke andar restart
REM kar deta hai. pythonw na mile to python.exe hidden fallback hai.
if not exist "%DATA_DIR%" mkdir "%DATA_DIR%"
set "SERVER_EXE=%VENV_PYW%"
if not exist "%SERVER_EXE%" set "SERVER_EXE=%VENV_PY%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%SERVER_EXE%' -ArgumentList '-m','ora_dot.main' -WorkingDirectory '%INSTALL_DIR%' -WindowStyle Hidden -RedirectStandardOutput '%DATA_DIR%\server.log' -RedirectStandardError '%DATA_DIR%\server.err.log'"

REM --- 4. Wait until the server answers, then open the browser. ---
REM Poll the real health endpoint (GET /api/health returns 200 when the
REM server is up -- or 401 since P0 token auth landed, which also proves
REM the server is listening). A cold start takes up to about 2 minutes,
REM so allow about 4 minutes before giving up. Never open a dead page: on
REM timeout this prints an error and waits, so the window stays open.
echo Waiting for ORA dot to start...
goto :wait_health
:wait_for_other_start
REM Another launcher claimed the start-lock first. Wait up to about
REM 1 minute for its server to answer, then attach to it. If it never
REM answers, refuse cleanly instead of starting a second server.
echo Another ORA dot start is already in progress. Waiting up to 1 minute...
for /L %%i in (1,1,12) do (
    curl -s -o nul -w "%%{http_code}" "%HEALTH_URL%" 2>nul | findstr /C:"200" /C:"401" >nul
    if not errorlevel 1 goto :server_up
    ping -n 6 127.0.0.1 >nul 2>nul
)
echo The other ORA dot start did not finish. Close its window, wait a
echo minute, then run this launcher again.
pause
exit /b 1
:wait_health
for /L %%i in (1,1,48) do (
    curl -s -o nul -w "%%{http_code}" "%HEALTH_URL%" 2>nul | findstr /C:"200" /C:"401" >nul
    if not errorlevel 1 goto :server_up
    ping -n 6 127.0.0.1 >nul 2>nul
)
echo ORA dot did not start within 4 minutes.
echo Check %DATA_DIR%\server.err.log for an error, then run this launcher again.
"%VENV_PY%" -m ora_dot.single_instance release
pause
exit /b 1
:server_up
REM The start-lock is held only while the server is starting. Drop it
REM now that health answers. A no-op when this launch attached to a
REM server another launcher started (no lock was ever claimed).
"%VENV_PY%" -m ora_dot.single_instance release
REM --- 5. Tray companion: global hotkey + tray icon + window pin. ---
REM Started only once the server is up. The companion stops itself
REM when the server goes away, and it never acts on its own: a hotkey
REM only opens Dot in the browser. pythonw, so no console window.
if exist "%INSTALL_DIR%\desktop\dot_companion.py" start /min "ORA dot tray" "%INSTALL_DIR%\venv\Scripts\pythonw.exe" "%INSTALL_DIR%\desktop\dot_companion.py"
start "" "http://127.0.0.1:8898"
echo ORA dot is running hidden - no server window to close. The watchdog restarts it if it crashes.
echo This window can be closed now — the app keeps running.
pause
endlocal
exit /b 0

:already_running
echo ORA dot is already running. Opening it in the browser...
echo It runs hidden and the watchdog keeps it alive - no window to close.
if exist "%INSTALL_DIR%\desktop\dot_companion.py" start /min "ORA dot tray" "%INSTALL_DIR%\venv\Scripts\pythonw.exe" "%INSTALL_DIR%\desktop\dot_companion.py"
start "" "http://127.0.0.1:8898"
echo ORA dot is running hidden. This window can be closed now.
pause
endlocal
