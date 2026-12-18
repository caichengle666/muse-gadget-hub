@echo off
rem ASCII only: cmd misreads UTF-8 batch files, so the menu lives in Muse-Gadget.ps1.
rem Default: bundled native x64 dashboard; menu and numeric arguments keep the PowerShell fallback.
if "%~1"=="" (
  if exist "%~dp0Muse-Gadget-Gui.exe" (
    start "" "%~dp0Muse-Gadget-Gui.exe"
  ) else (
    start "" powershell.exe -WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File "%~dp0Muse-Gadget.ps1" tray
  )
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Muse-Gadget.ps1" %*
)
