@echo off
setlocal
set "ROOT=%~dp0.."
pushd "%ROOT%"
set "CXX=x86_64-w64-mingw32-g++"
where %CXX% >nul 2>&1
if errorlevel 1 set "CXX=g++"
for /f "delims=" %%T in ('%CXX% -dumpmachine') do set "TARGET=%%T"
echo Compiler target: %TARGET%
echo Building Muse Gadget GUI for Windows x64...
echo %TARGET% | findstr /b /c:"x86_64" >nul
if errorlevel 1 goto wrong_target
%CXX% -std=c++17 -O2 -Wall -Wextra -Werror -municode -mwindows -static -static-libgcc -static-libstdc++ windows\Muse-Gadget-Gui.cpp -o Muse-Gadget-Gui.exe -lcomctl32 -lgdi32 -luser32 -lshell32 -lmsimg32 -ladvapi32
if errorlevel 1 goto build_failed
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
