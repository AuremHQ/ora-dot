#!/usr/bin/env bash
# Build the ORA dot Windows installer on this VM (Linux).
# Needs: python3, makensis (NSIS 3 — `sudo apt-get install nsis`).
# Output: installer/ORADotSetup.exe — a real Windows installer.
# The .exe cannot be run here (it is a Windows program); it is
# verified by compiling cleanly + the installer test suite.
set -e
cd "$(dirname "$0")/.."
python3 installer/package.py
# Absolute path: makensis resolves __FILEDIR__ cleanly that way.
makensis "$PWD/installer/ora-dot.nsi"
ls -la installer/ORADotSetup.exe
