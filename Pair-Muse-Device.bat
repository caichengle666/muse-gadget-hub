@echo off
cd /d "%~dp0"
title Pair Muse Device
echo Pair this PC as a Muse device (one time only).
echo Prerequisite: Zadig replaced the Bluetooth adapter driver with WinUSB, then rebooted.
echo First run asks for your SDK token (masked input, saved locally).
echo.
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found. Install Python 3.11+ from python.org and check "Add python.exe to PATH".
  pause
  exit /b 1
)
python -c "import usb, cryptography, websockets" >nul 2>nul
if errorlevel 1 (
  echo Installing dependencies...
  python -m pip install pyusb libusb-package cryptography websockets comtypes mss Pillow
  if errorlevel 1 (
    echo Dependency install failed. See the error above.
    pause
    exit /b 1
  )
)
set "PROXY="
if exist "%~dp0proxy.txt" set /p PROXY=<"%~dp0proxy.txt"
echo.
echo Advertising. On the phone: Muse app, Add Device, tap MuseGadget-XXXXXX.
echo When asked to confirm, press Enter in this window.
echo For the Wi-Fi step, enter any SSID (this PC already has network).
echo.
if "%PROXY%"=="" (
  python winpair.py --random-addr %*
) else (
  python winpair.py --random-addr --proxy %PROXY% %*
)
echo.
if errorlevel 1 (
  echo Pairing failed. Send the log above for diagnosis.
) else (
  echo Pairing succeeded. Double-click Start-Muse-Control.bat to go online,
  echo then Install-Autostart.bat for logon autostart.
  echo Bluetooth is not needed after pairing; the adapter driver can be restored.
)
pause
