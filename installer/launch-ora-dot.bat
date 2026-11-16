@echo off
REM ORA dot launcher — starts the app on this PC.
REM
REM What it does, in order:
REM   1. Makes sure Ollama is running (starts it hidden if not).
REM   2. Pulls the default model qwen3:8b the first time (about 5 GB,
REM      once only — skipped on later starts when it is already there).
REM   3. Starts the ORA dot server on http://127.0.0.1:8898.
REM   4. Opens the app in the default browser.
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
    echo First run: downloading the qwen3:8b model (about 5 GB, once only)...
    ollama pull qwen3:8b
    if errorlevel 1 (
        echo The model download failed. Check the internet connection
        echo and run this launcher again.
        pause
        exit /b 1
    )
)

REM --- 3 + 4. Start the server, then open the browser. ---
echo Starting ORA dot on http://127.0.0.1:8898 ...
start "ORA dot" /min "%VENV_PY%" -m ora_dot.main
REM Give the server a moment to come up, then open it.
ping -n 6 127.0.0.1 >nul 2>nul
start "" "http://127.0.0.1:8898"
echo ORA dot is running. To stop it, close the separate "ORA dot" window.
echo This window can be closed now — the app keeps running.
pause
endlocal
