@echo off
rem ASCII only: cmd misreads UTF-8 batch files, so the menu lives in Muse-Gadget.ps1.
rem Usage: Muse-Gadget.bat [1-8]  runs that menu item directly.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Muse-Gadget.ps1" %*
