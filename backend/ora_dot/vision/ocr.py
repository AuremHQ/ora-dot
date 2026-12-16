"""F2a OCR skill: screenshot / document image -> text (Darja 1, low).

Engine choice (P4, honest): ZERO new pip dependencies.
  1. Windows.Media.Ocr — the OCR engine built into Windows 10 1809+ /
     Windows 11, called through Windows PowerShell 5.1 (also built in).
     Download: 0 GB. Needs an OCR language pack for the language
     (English usually present with the display language).
  2. Tesseract binary, only if it is already on PATH on the PC.
     This code never installs anything — no pip, no downloads.
If neither engine is present, read_text returns an approval card
(engine_missing) instead of crashing or installing behind the user.
Whitelist note: pytesseract / easyocr / rapidocr are NOT on the P4
dependency whitelist (forge/manifest.py), so they are not used.
"""
import platform
import shutil
import subprocess
from pathlib import Path

_PS_OCR = r"""
param([string]$ImagePath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
function Await($op, $type) {
  $m = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
      $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } |
    Select-Object -First 1
  $task = $m.MakeGenericMethod($type).Invoke($null, @($op))
  $task.Wait(-1) | Out-Null
  $task.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Error 'no OCR language pack'; exit 3 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$result.Text
"""


def _windows_ocr(path: Path) -> str:
    ps = shutil.which("powershell") or shutil.which("powershell.exe")
    if not ps:
        raise RuntimeError("powershell not found")
    proc = subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
         _PS_OCR, "-ImagePath", str(path.resolve())],
        check=False, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "windows ocr failed")
    return proc.stdout.strip()


def _tesseract_ocr(path: Path) -> str:
    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("tesseract not on PATH")
    proc = subprocess.run([exe, str(path), "stdout"],
                          check=False, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "tesseract failed")
    return proc.stdout.strip()


def detect_engines():
    """[(name, fn)] for engines actually present on this machine."""
    found = []
    if platform.system() == "Windows":
        found.append(("windows-media-ocr", _windows_ocr))
    if shutil.which("tesseract"):
        found.append(("tesseract", _tesseract_ocr))
    return found


ENGINE_CARD = {
    "kind": "ocr_engine",
    "engine": "Windows.Media.Ocr (built into Windows 10/11)",
    "download_gb": 0,
    "requires_approval": True,
    "action": ("No OCR engine found on this PC. Windows built-in OCR "
               "needs no download; if the language pack is missing, add "
               "it in Settings > Time & language > Language & region "
               "(Optical character recognition). Nothing was installed."),
}


def read_text(image_path, engines=None) -> dict:
    path = Path(image_path)
    if not path.is_file():
        return {"status": "error", "error": f"image not found: {path}"}
    if engines is None:
        engines = detect_engines()
    else:  # injected callables (tests / callers)
        engines = [(getattr(fn, "__name__", "injected"), fn)
                   for fn in engines]
    if not engines:
        return {"status": "engine_missing", "card": dict(ENGINE_CARD)}
    errors = []
    for name, fn in engines:
        try:
            return {"status": "ok", "text": fn(path), "engine": name}
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            errors.append(f"{name}: {exc}")
    return {"status": "error", "error": "; ".join(errors),
            "card": dict(ENGINE_CARD)}
