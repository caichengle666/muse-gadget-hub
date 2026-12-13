@echo off
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs" & exit /b)
title Muse Gadget Windows (Admin)
python -m pip install -q pyusb libusb-package cryptography websockets comtypes mss Pillow
echo Starting daemon as Administrator... Ctrl+C to stop.
python windaemon.py %*
pause
