; ORA dot — Windows installer (NSIS 3).
;
; Installs ORA dot for one user, no admin needed:
;   - Checks for Python 3.12+; downloads and installs it per-user if missing.
;   - Checks for Ollama; downloads and installs it if missing.
;   - Copies the app payload (assembled by installer/package.py into
;     installer/staging/ora-dot/), creates a venv, installs the Python
;     dependencies, installs Chromium for the browser worker.
;   - Desktop + Start Menu shortcuts to launch-ora-dot.bat, which starts
;     Ollama, pulls the default model qwen3:8b on first run, starts the
;     server on http://127.0.0.1:8898, and opens the browser.
;   - Registers the "ORA Dot Watchdog" scheduled task (logon +
;     every 2 minutes) so a crashed/closed server restarts hidden.
;   - The model download (~5 GB) happens on first launch, not during
;     install, so the installer itself stays small and fast.
;
; Build: installer/build-installer.sh (VM, needs makensis) or
;        installer/build-installer.ps1 (Windows, downloads NSIS if needed).
; The payload must be staged first — package.py fails loudly if the
; built frontend (frontend/dist) is missing.

!define APP_NAME "ORA dot"
!define VERSION "0.1.0"
!define PUBLISHER "Ora by Aurem"
!define PYTHON_VERSION "3.12.7"
!define PYTHON_URL "https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe"
!define OLLAMA_URL "https://ollama.com/download/OllamaSetup.exe"

; Payload assembled by installer/package.py (relative to this script).
!define STAGING "${__FILEDIR__}/staging/ora-dot"

!include "MUI2.nsh"
!include "LogicLib.nsh"

Name "${APP_NAME} ${VERSION}"
OutFile "${__FILEDIR__}/ORADotSetup.exe"
InstallDir "$LOCALAPPDATA\ORA dot"
RequestExecutionLevel user
SetCompressor /SOLID lzma
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${APP_NAME}"
VIAddVersionKey "FileDescription" "${APP_NAME} — local AI workspace installer"
VIAddVersionKey "LegalCopyright" "(c) ${PUBLISHER}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "CompanyName" "${PUBLISHER}"

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\launch-ora-dot.bat"
!define MUI_FINISHPAGE_RUN_TEXT "Run ORA dot now"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Var PythonExe

; --- Helpers ---------------------------------------------------------------

; Check Python 3.12+ is usable. Sets $PythonExe to "python" when the
; version on PATH is good; leaves it empty otherwise.
Function CheckPython
    StrCpy $PythonExe ""
    nsExec::ExecToStack 'python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"'
    Pop $0 ; exit code: 0 = Python 3.12+ on PATH
    Pop $1 ; output (ignored)
    ${If} $0 == 0
        StrCpy $PythonExe "python"
    ${EndIf}
FunctionEnd

; Install Python 3.12 per-user (quiet), then point $PythonExe at it.
Function InstallPython
    DetailPrint "Python 3.12+ not found — downloading Python ${PYTHON_VERSION}..."
    NSISdl::Download "${PYTHON_URL}" "$TEMP\python-${PYTHON_VERSION}-amd64.exe"
    Pop $0
    ${If} $0 != "success"
        MessageBox MB_OK|MB_ICONSTOP "Could not download Python ($0).$\nCheck the internet connection and run the installer again, or install Python 3.12 by hand from python.org first."
        Abort
    ${EndIf}
    DetailPrint "Installing Python ${PYTHON_VERSION} (per-user, no admin)..."
    ExecWait '"$TEMP\python-${PYTHON_VERSION}-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0' $0
    Delete "$TEMP\python-${PYTHON_VERSION}-amd64.exe"
    ${If} $0 != 0
        MessageBox MB_OK|MB_ICONSTOP "The Python installer failed (code $0). Install Python 3.12 by hand from python.org, then run this installer again."
        Abort
    ${EndIf}
    ; A fresh install is not on this process's PATH yet — use its full path.
    StrCpy $PythonExe "$LOCALAPPDATA\Programs\Python\Python312\python.exe"
    nsExec::ExecToStack '"$PythonExe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"'
    Pop $0
    Pop $1
    ${If} $0 != 0
        MessageBox MB_OK|MB_ICONSTOP "Python 3.12 was installed but this installer cannot run it. Install Python 3.12 by hand from python.org, then run this installer again."
        Abort
    ${EndIf}
FunctionEnd

; Check Ollama is installed. Returns 0 in $0 when Ollama runs.
; The bare name first, then the per-user install path: after
; InstallOllama this same process still holds the pre-install PATH,
; so `ollama` alone is not found and a clean install would abort
; even though Ollama installed fine (same reason InstallPython
; uses Python's full path). watchdog.ps1 uses this exact path too.
Function CheckOllama
    nsExec::ExecToStack 'ollama --version'
    Pop $0
    Pop $1
    ${If} $0 != 0
        nsExec::ExecToStack '"$LOCALAPPDATA\Programs\Ollama\ollama.exe" --version'
        Pop $0
        Pop $1
    ${EndIf}
FunctionEnd

Function InstallOllama
    DetailPrint "Ollama not found — downloading Ollama..."
    NSISdl::Download "${OLLAMA_URL}" "$TEMP\OllamaSetup.exe"
    Pop $0
    ${If} $0 != "success"
        MessageBox MB_OK|MB_ICONSTOP "Could not download Ollama ($0).$\nCheck the internet connection and run the installer again, or install Ollama by hand from ollama.com first."
        Abort
    ${EndIf}
    DetailPrint "Installing Ollama..."
    ExecWait '"$TEMP\OllamaSetup.exe" /S' $0
    Delete "$TEMP\OllamaSetup.exe"
    ${If} $0 != 0
        MessageBox MB_OK|MB_ICONSTOP "The Ollama installer failed (code $0). Install Ollama by hand from ollama.com, then run this installer again."
        Abort
    ${EndIf}
    Call CheckOllama
    ${If} $0 != 0
        MessageBox MB_OK|MB_ICONSTOP "Ollama was installed but this installer cannot run it. Install Ollama by hand from ollama.com, then run this installer again."
        Abort
    ${EndIf}
FunctionEnd

; --- Install ---------------------------------------------------------------

Section "ORA dot" SecMain
    Call CheckPython
    ${If} $PythonExe == ""
        Call InstallPython
    ${EndIf}

    Call CheckOllama
    ${If} $0 != 0
        Call InstallOllama
    ${EndIf}

    SetOutPath "$INSTDIR"
    DetailPrint "Copying ORA dot ${VERSION}..."
    ; Forward slashes: makensis on Linux treats a backslash in the file
    ; spec as a literal character, so "staging\*" finds nothing when the
    ; script path is relative. NSIS on Windows accepts "/" here too.
    File /r "${STAGING}\*.*"

    DetailPrint "Creating the Python environment (one-time)..."
    ExecWait '"$PythonExe" -m venv "$INSTDIR\venv"' $0
    ${If} $0 != 0
        MessageBox MB_OK|MB_ICONSTOP "Could not create the Python environment (code $0). Run the installer again, or install Python 3.12 by hand first."
        Abort
    ${EndIf}

    DetailPrint "Installing ORA dot dependencies (needs internet)..."
    ExecWait '"$INSTDIR\venv\Scripts\python.exe" -m pip install --quiet --upgrade pip' $0
    ExecWait '"$INSTDIR\venv\Scripts\python.exe" -m pip install --quiet -r "$INSTDIR\requirements.txt"' $0
    ${If} $0 != 0
        MessageBox MB_OK|MB_ICONSTOP "Installing the Python dependencies failed (code $0). Check the internet connection and run the installer again."
        Abort
    ${EndIf}

    ; Chromium for the isolated browser worker. Not fatal: the app still
    ; runs without it — only the browser tools fail until the user runs
    ; `playwright install chromium` by hand.
    DetailPrint "Installing Chromium for the browser worker..."
    ExecWait '"$INSTDIR\venv\Scripts\python.exe" -m playwright install chromium' $0
    ${If} $0 != 0
        DetailPrint "WARNING: Chromium install failed (code $0) — browser tools will not work until you run: venv\Scripts\python.exe -m playwright install chromium"
    ${EndIf}

    CreateDirectory "$SMPROGRAMS\ORA dot"
    CreateShortCut "$SMPROGRAMS\ORA dot\ORA dot.lnk" "$INSTDIR\launch-ora-dot.bat"
    CreateShortCut "$DESKTOP\ORA dot.lnk" "$INSTDIR\launch-ora-dot.bat"

    ; Desktop shell (v2 lane D): dot:// deep links + right-click
    ; "Ask Dot". Per-user (HKCU), no admin. The handler is
    ; desktop\ask_dot.py, run with the venv's pythonw so no console
    ; window appears. Ask Dot only PREFILLS the composer — nothing
    ; is sent until the user presses Send.
    WriteRegStr HKCU "Software\Classes\dot" "" "URL:ORA Dot link"
    WriteRegStr HKCU "Software\Classes\dot" "URL Protocol" ""
    WriteRegStr HKCU "Software\Classes\dot\DefaultIcon" "" "$INSTDIR\venv\Scripts\pythonw.exe"
    WriteRegStr HKCU "Software\Classes\dot\shell\open\command" "" '"$INSTDIR\venv\Scripts\pythonw.exe" "$INSTDIR\desktop\ask_dot.py" "%1"'
    WriteRegStr HKCU "Software\Classes\*\shell\AskDot" "" "Ask Dot"
    WriteRegStr HKCU "Software\Classes\*\shell\AskDot\command" "" '"$INSTDIR\venv\Scripts\pythonw.exe" "$INSTDIR\desktop\ask_dot.py" "%1"'
    WriteRegStr HKCU "Software\Classes\Directory\shell\AskDot" "" "Ask Dot"
    WriteRegStr HKCU "Software\Classes\Directory\shell\AskDot\command" "" '"$INSTDIR\venv\Scripts\pythonw.exe" "$INSTDIR\desktop\ask_dot.py" "%1"'

    ; Watchdog (Dec 16 root cause): server pehle minimized console
    ; window me chalta tha - window band/crash = Dot band, koi restart
    ; nahi, log bhi nahi. Ab watchdog.ps1 -Register do scheduled task
    ; banata hai: "ORA Dot Watchdog Loop" (logon + har 5 minute
    ; self-revival, 10s health poll) aur "ORA Dot Watchdog" backup
    ; (boot + logon + har 1 minute). Crash par turant hidden restart;
    ; slow health (busy Dot) par 12 checks + 270s hang ke baad hi
    ; restart, log data\watchdog.log me. Register fail ho to install
    ; abort nahi hota - sirf warning, Dot launcher se phir bhi chalta hai.
    ; Register logic watchdog.ps1 -Register me hai (quoting saaf).
    DetailPrint "Registering the ORA Dot Watchdog task (auto-restart)..."
    ExecWait 'powershell -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\watchdog.ps1" -Register' $0
    ${If} $0 != 0
        DetailPrint "WARNING: watchdog task register nahi hua (code $0) - Dot crash ho to launcher dobara chalana padega."
    ${EndIf}

    WriteUninstaller "$INSTDIR\Uninstall.exe"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot" "DisplayName" "${APP_NAME} ${VERSION}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot" "Publisher" "${PUBLISHER}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot" "UninstallString" "$INSTDIR\Uninstall.exe"
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot" "NoModify" 1
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot" "NoRepair" 1
SectionEnd

; --- Uninstall -------------------------------------------------------------

Section "Uninstall"
    ; Watchdog sabse pehle band karo, warna uninstall ke beech me wo
    ; server dobara start kar dega. Task + script dono delete.
    ExecWait 'powershell -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\watchdog.ps1" -Unregister' $0
    Delete "$INSTDIR\watchdog.ps1"
    Delete "$DESKTOP\ORA dot.lnk"
    Delete "$SMPROGRAMS\ORA dot\ORA dot.lnk"
    RMDir "$SMPROGRAMS\ORA dot"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ORA dot"
    ; Desktop shell (v2 lane D): remove the dot:// protocol and the
    ; Ask Dot context menus registered at install time.
    DeleteRegKey HKCU "Software\Classes\dot"
    DeleteRegKey HKCU "Software\Classes\*\shell\AskDot"
    DeleteRegKey HKCU "Software\Classes\Directory\shell\AskDot"

    ; App files and the venv go; user data is asked about, never silently deleted.
    RMDir /r "$INSTDIR\backend"
    RMDir /r "$INSTDIR\desktop"
    RMDir /r "$INSTDIR\frontend"
    RMDir /r "$INSTDIR\venv"
    Delete "$INSTDIR\requirements.txt"
    Delete "$INSTDIR\README.md"
    Delete "$INSTDIR\manifest.json"
    Delete "$INSTDIR\launch-ora-dot.bat"
    Delete "$INSTDIR\Uninstall.exe"
    MessageBox MB_YESNO|MB_ICONQUESTION "Also delete your ORA dot data (chats, memory, documents, notes)?$\nThis cannot be undone." IDYES delete_data
    Goto keep_data
    delete_data:
    RMDir /r "$INSTDIR\data"
    keep_data:
    RMDir "$INSTDIR"
SectionEnd
