"""OCR Windows invocation fix (2026-12-18, Teji screenshot fail).

Root cause proof (PC par asal run): `_windows_ocr` script ko
`powershell -Command <script> -ImagePath <path>` se chalata tha.
PowerShell 5.1 me -Command ke baad ke args command string ka hissa ban
jate hain, param() bind nahi hota, $ImagePath null rehta hai, aur
GetFileFromPathAsync(null) se poori chain AggregateException par gir
jati hai — engine aur en-US language pack dono theek the. Wahi script
`-File script.ps1 -ImagePath path` se "HELLO OCR TEST 123" sahi padhti
hai. Ye tests usi shape ko pin karte hain: script temp .ps1 file se
-File route par jaye, param asal me bind ho, aur fail par wajah saaf
Hinglish me mile — "language pack missing lagta hai" wala guess nahi.
"""
import subprocess
from pathlib import Path

import pytest
from ora_dot.vision import ocr


@pytest.fixture()
def image(tmp_path):
    p = tmp_path / "shot.png"
    p.write_bytes(b"\x89PNG fake")
    return p


def _capture_run(monkeypatch, returncode=0, stdout="HELLO", stderr=""):
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    monkeypatch.setattr(ocr.subprocess, "run", fake_run)
    monkeypatch.setattr(ocr.shutil, "which",
                        lambda name: "powershell.exe")
    return calls


def test_windows_ocr_uses_file_route_so_param_binds(image, monkeypatch):
    calls = _capture_run(monkeypatch)
    assert ocr._windows_ocr(image) == "HELLO"
    argv = calls[0]
    # -Command route hi bug tha: param() kabhi bind nahi hota tha.
    assert "-Command" not in argv
    assert "-File" in argv
    script = Path(argv[argv.index("-File") + 1])
    assert script.suffix == ".ps1"
    assert argv[-2:] == ["-ImagePath", str(image.resolve())]
    # temp script kaam ke baad saaf ho jaye, kachra na bache
    assert not script.exists()


def test_windows_ocr_script_has_language_fallback():
    # User-profile language par engine na bane to jo OCR languages PC
    # par asal me hain unme se try ho — bina kuch install kiye.
    assert "AvailableRecognizerLanguages" in ocr._PS_OCR
    assert "TryCreateFromLanguage" in ocr._PS_OCR


def test_no_language_pack_error_is_exact_not_guess(image, monkeypatch):
    _capture_run(monkeypatch, returncode=3,
                 stderr="OCR_NO_LANGUAGE_PACK available=")
    with pytest.raises(RuntimeError) as ei:
        ocr._windows_ocr(image)
    msg = str(ei.value)
    assert "language pack" in msg
    assert "Settings" in msg  # exact install step, guess nahi
    assert "lagta hai" not in msg


def test_decode_failure_error_names_image_not_language(image, monkeypatch):
    _capture_run(monkeypatch, returncode=4,
                 stderr="OCR_IMAGE_DECODE_FAIL The component cannot be found")
    with pytest.raises(RuntimeError) as ei:
        ocr._windows_ocr(image)
    msg = str(ei.value)
    assert "image" in msg.lower()
    assert "pack missing" not in msg


def test_read_text_error_carries_honest_message(image):
    def boom(_p):
        raise RuntimeError("OCR fail: asal wajah ye hai")

    out = ocr.read_text(image, engines=[boom])
    assert out["status"] == "error"
    assert "asal wajah" in out["error"]
    assert "lagta hai" not in out["error"]


def test_chat_message_shows_real_ocr_error_not_pack_guess(tmp_path):
    from types import SimpleNamespace

    from ora_dot.vision import chat_link

    img = tmp_path / "screenshot.png"
    img.write_bytes(b"\x89PNG fake")
    out = chat_link.read_image(
        SimpleNamespace(data_dir=tmp_path, workdir=tmp_path),
        str(img), hint="screenshot",
        ocr_fn=lambda p: {"status": "error",
                          "error": "windows-media-ocr: Image file "
                                   "khul/decode nahi hui"},
        vlm_fn=lambda p, q=None: {"status": "model_missing"})
    assert out["ok"] is False
    assert "decode nahi hui" in out["message"]
    assert "engine nahi mila" not in out["message"]
