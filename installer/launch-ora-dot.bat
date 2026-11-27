@echo off
REM ORA dot launcher — starts the app on this PC.
REM
REM What it does, in order:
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
set "DATA_DIR=%LOCALAPPDATA%\ORA dot\data"
set "ORA_DOT_DATA_DIR=%DATA_DIR%"
set "PYTHONPATH=%INSTALL_DIR%\backend"
set "ORA_DOT_MODEL=qwen3:8b"

if not exist "%VENV_PY%" (
    echo ORA dot is not installed properly — venv\Scripts\python.exe is missing.
    echo Please run the ORA dot installer again.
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

REM --- 3. Start the server. ---
echo Starting ORA dot on http://127.0.0.1:8898 ...
start "ORA dot" /min "%VENV_PY%" -m ora_dot.main

REM --- 4. Wait until the server answers, then open the browser. ---
REM Poll the real health endpoint (GET /api/health returns 200 when the
REM server is up -- or 401 since P0 token auth landed, which also proves
REM the server is listening). A cold start takes up to about 2 minutes,
REM so allow about 4 minutes before giving up. Never open a dead page: on
REM timeout this prints an error and waits, so the window stays open.
echo Waiting for ORA dot to start...
where curl >nul 2>nul
if errorlevel 1 (
    echo curl.exe is not on PATH, so this launcher cannot check whether
    echo the server is up. Please run Windows Update, then run this
    echo launcher again.
    pause
    exit /b 1
)
set "HEALTH_URL=http://127.0.0.1:8898/api/health"
for /L %%i in (1,1,48) do (
    curl -s -o nul -w "%%{http_code}" "%HEALTH_URL%" 2>nul | findstr /C:"200" /C:"401" >nul
    if not errorlevel 1 goto :server_up
    ping -n 6 127.0.0.1 >nul 2>nul
)
echo ORA dot did not start within 4 minutes.
echo Check the separate "ORA dot" window for an error, then run this launcher again.
pause
exit /b 1
:server_up
REM --- 5. Tray companion: global hotkey + tray icon + window pin. ---
REM Started only once the server is up. The companion stops itself
REM when the server goes away, and it never acts on its own: a hotkey
REM only opens Dot in the browser. pythonw, so no console window.
if exist "%INSTALL_DIR%\desktop\dot_companion.py" start /min "ORA dot tray" "%INSTALL_DIR%\venv\Scripts\pythonw.exe" "%INSTALL_DIR%\desktop\dot_companion.py"
start "" "http://127.0.0.1:8898"
echo ORA dot is running. To stop it, close the separate "ORA dot" window.
echo This window can be closed now — the app keeps running.
pause
endlocal
