# Vision skills — F2a OCR + F2b VLM (Self-Ability v3, Darja 1 / low)

## F2a OCR (`read-image-text`)
- Engine: **Windows.Media.Ocr**, built into Windows 10 1809+ / 11,
  called via built-in Windows PowerShell 5.1. **Download: 0 GB.**
- Fallback: Tesseract binary only if already on PATH.
- Dependencies: **none** (P4 whitelist untouched — pytesseract /
  easyocr / rapidocr are not whitelisted and are not used; no pip).
- No engine on the PC -> returns an approval card, installs nothing.
  English OCR pack usually ships with the display language; other
  languages need Settings > Time & language > Language & region.

## F2b VLM (`describe-image`)
- Local Ollama (localhost:11434). Default `qwen2.5vl:7b` Q4:
  ~6.0 GB download, ~6.5 GB VRAM at small context — fits 8 GB VRAM
  alone, not beside Dot's big default model (Ollama swaps).
  Fallback `moondream`: ~1.7 GB download, weaker.
- Model missing -> download card (size + est. time at 25/50/100 Mbps).
  `request_download` refuses without explicit approval. Sizes are
  approximate library figures; re-check on the card at GO time.

## Router
Hint or filename: screenshot/document/invoice -> OCR;
photo/scene -> VLM. Auto: OCR probe first, dense text (>=12 words)
stays OCR, sparse falls through to VLM.

## Not verified here
Real Windows OCR run and real VLM run need Teji's PC and (for VLM)
his download GO. Tests fake engines/HTTP and generate PNG fixtures
in code (snapshot route is UTF-8 only, no binary fixtures).
