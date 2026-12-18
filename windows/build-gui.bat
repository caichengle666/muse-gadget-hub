@echo off
setlocal
set "ROOT=%~dp0.."
pushd "%ROOT%"
set "CXX=x86_64-w64-mingw32-g++"
set "WINDRES=x86_64-w64-mingw32-windres"
where %CXX% >nul 2>&1
if errorlevel 1 set "CXX=g++"
where %WINDRES% >nul 2>&1
if errorlevel 1 set "WINDRES=windres"
for /f "delims=" %%T in ('%CXX% -dumpmachine') do set "TARGET=%%T"
echo Compiler target: %TARGET%
echo Building Muse Gadget GUI for Windows x64...
echo %TARGET% | findstr /b /c:"x86_64" >nul
if errorlevel 1 goto wrong_target
rem Icon, DPI-aware manifest and version info.
%WINDRES% --target=pe-x86-64 -I windows -i windows\Muse-Gadget-Gui.rc -O coff -o windows\Muse-Gadget-Gui.res
if errorlevel 1 goto build_failed
%CXX% -std=c++17 -O2 -Wall -Wextra -Werror -municode -mwindows -static -static-libgcc -static-libstdc++ windows\Muse-Gadget-Gui.cpp windows\Muse-Gadget-Gui.res -o Muse-Gadget-Gui.exe -lgdiplus -lcomctl32 -lgdi32 -luser32 -lshell32 -lmsimg32 -ladvapi32 -lole32 -lsetupapi -lbcrypt -lurlmon -luuid
if errorlevel 1 goto build_failed
del /q windows\Muse-Gadget-Gui.res >nul 2>&1
echo Built: Muse-Gadget-Gui.exe
popd
endlocal
exit /b 0

:wrong_target
echo ERROR: the selected compiler is not an x64 target.
popd
endlocal
exit /b 2

:build_failed
set "BUILD_ERROR=%ERRORLEVEL%"
popd
endlocal & exit /b %BUILD_ERROR%
