@echo off
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs" & exit /b)
powershell -ExecutionPolicy Bypass -File "%~dp0install-autostart.ps1" -Admin -StartNow
pause
