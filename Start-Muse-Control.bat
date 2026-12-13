@echo off
cd /d "%~dp0"
title Muse Gadget Windows
python -m pip install -q pyusb libusb-package cryptography websockets comtypes mss Pillow
echo Starting daemon... Ctrl+C to stop. First run asks for SDK token.
python windaemon.py %*
pause
